"""Once a day, check the live published data against the raw uploads. Silent unless something fails.

    python tools/daily_data_check.py [--no-popup]                  the daily check (the 05:15 task)
    python tools/daily_data_check.py --all [--rules NAME ...]      every run and rule
    python tools/daily_data_check.py --changed                     the runs new or changed since the last pass
    python tools/daily_data_check.py --runs slug:ts ... | --runs-file F [--stage gamma]    those runs

The daily check (no arguments) judges the runs that are new, changed or still failing by the rules that judge
one run, runs every site-wide rule over every run, and compares every stored total, each time. It checks every
run by every rule only when there is no baseline. A rule whose hash moved (the code it runs, or an input or game
data file it reads) is run over every run, and its stored figures are worked out again; it takes the new hash once
it has given an answer.

--changed and --runs are the scoped checks for after a patch (tools/scoped_check.py): the files of other runs are
not opened, and a site-wide rule that cannot be scoped is named as not run; each of their reports names the
site-wide rules it did not check, and those run again or carried as still failing.

The daily, --changed and --all checks record in the baseline each run that
passed; a failing run is judged again next time, and a failing rule that scoped mode does not run is run until
it passes. Totals a check could not compare give the verdict "not checked". --all --rules moves its rules only when it passes, and a
--runs check moves nothing. With no baseline --changed does one --all check and records what passed. --runs
writes last_runs.json, leaving the daily result alone. Only a check of every run has a time budget.

Memory: after waiting, the free commit memory is read. A check of every run needs about 8 GB with one worker and
0.2 GB for each further one; any other check 3.5 GB and 0.5 GB for each further one. It uses as many of its 6
workers as fit. When not even one fits it fails and says how much is free and needed. A crash is logged with its
traceback as file, line and function only.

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
A check from the smst-daily-tests worktree first moves it to the commit that is live on prod (the site's
build.json) and, if HEAD changed, starts itself again once so the new code runs. If it cannot move, it checks with
the code it has, says so in the log and shows a popup even on a pass. A check of listed runs moves nothing.
In a check of every run the rules share a time budget; one that takes long is named as slow without an alert.
An alert is shown when a rule fails for a run that
is not one of the rule's known mistakes and that tools/daily_data_check_accepted.json does not account for, when a rule checked nothing, was
skipped, raised or ran out of time, or when the check
could not finish. The daily, --changed and --all checks install the download ledger (tools/s3_ledger.py)
when it is missing or differs from the repo's, and fail when that install fails or the ledger shows an
unchanged object downloaded twice within LEDGER_WINDOW.
It also fails when the old upload check's test account (TEST_SLUG) is
in the live data; nothing of that account is excepted here. The same set of failures is shown once. Only the tool's own messages are logged: any
other exception may name an account, so its type and place only.

The accepted list holds conditions, never runs or players: {"rule", "version", "field", "reason"}.
tools/install_daily_data_check.ps1 registers the task.
"""
from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from collections import Counter
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import cache_home  # noqa: E402
import fast_json  # noqa: E402
import install_s3_ledger  # noqa: E402
import run_lock  # noqa: E402
import not_judged  # noqa: E402
import scoped_check  # noqa: E402
import step_meter  # noqa: E402
from daily_tests import default_popup, previous_result, write_json  # noqa: E402

cp = None  # check_published, imported only once the daily tests and any deploy are done with the worktree

BUCKET, REGION = "slay-my-stats-data", "us-west-2"
ACCEPTED = ROOT / "tools" / "daily_data_check_accepted.json"
KEEP_LOGS = 14
FETCHERS = 8
FEEDBACK_TABLE = "slay-my-stats-feedback"  # feedback_stack.TABLE_NAME
FEEDBACK_ENV = "prod"  # the partition of the live site's notes and reactions
WORKERS = 6
GB = 1024 ** 3
MEMORY_GB = {True: (8.0, 0.2), False: (3.5, 0.5)}  # {every run?: (with one worker, each further one)}
BUDGET_S = 600  # for all the rules of one check, the retries of site_totals included
SLOW_S = 30  # a rule over this much wall time (worker seconds / workers) is named as slow
MARGIN = dt.timedelta(minutes=15)  # an upload this close to the start may not be on the page yet
STALE_AFTER = dt.timedelta(days=2)
RUN_LIMIT = dt.timedelta(hours=2)  # the scheduled task's execution limit
LEDGER_WINDOW = dt.timedelta(days=2)  # a repeated download this recent fails the check
INSTALL_HINT = "install it with tools/install_daily_data_check.ps1"
UPLOADED = re.compile(r"(\d{8}T\d{6})Z-")  # the start of a raw file's name


class Failure(Exception):
    """A reason the check could not finish. Its text is logged: it must never hold a key or a path."""


TEST_SLUG = "uploadchecktest"   # the retired upload check's test account: never expected in live data
ROUNDS = 5  # downloads of a published folder that keeps changing
TOTALS_RETRIES, TOTALS_WAIT_S = 3, 60
POLL_S, WAIT_S = 30, 90 * 60  # for the daily tests and a deploy
DEPLOY_REFETCHES = 3
DEPLOY_LOCK = "slay-my-stats-deploy.lock"  # deploy.LOCK_NAME
MONTH_KEY = re.compile(r"users/[^/]+/\d{4}-\d{2}\.json\.gz")
SUMMARY_KEY = re.compile(r"users/[^/_][^/]*\.json\.gz")  # says which parser read a profile
SITE_KEY = re.compile(r"users/(_[^/]*|[^/]+/_(seeds|coop))\.json\.gz")
PACK_KEYS = ("mod/v1/pack.json.gz", "mod/v1/pack.meta.json.gz")
LISTED = ("users/", "raw/", "mod/")  # whose change times go in listing.json
TITLE = "Slay My Stats data check"
RESTARTED = "SMST_DATA_CHECK_RESTARTED"  # set for the second start: what the first one hands it, as JSON
EXPIRED_TYPES = {"UnauthorizedSSOTokenError", "SSOTokenLoadError", "TokenRetrievalError"}
EXPIRED_CODES = {"ExpiredToken", "ExpiredTokenException", "RequestExpired"}


def error_code(e: BaseException) -> str:
    response = getattr(e, "response", None)
    return response.get("Error", {}).get("Code", "") if isinstance(response, dict) else ""


def free_commit_gb() -> float | None:
    """The memory this process can still commit, in GB. None where Windows cannot be asked."""
    if not hasattr(ctypes, "windll"):
        return None

    class Status(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
                    *((name, ctypes.c_ulonglong) for name in ("total_physical", "free_physical", "total_commit",
                                                              "free_commit", "total_virtual", "free_virtual",
                                                              "free_extended"))]

    status = Status(length=ctypes.sizeof(Status))
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return status.free_commit / GB


def fit_workers(wanted: int, every_run: bool, free: float | None) -> int:
    """As many of `wanted` workers as `free` GB holds (MEMORY_GB). Raises Failure when not even one fits."""
    if free is None:
        return wanted
    one, more = MEMORY_GB[every_run]
    if free < one:
        raise Failure(f"not enough memory: {free:.1f} GB free, about {one:.1f} GB needed")
    return min(wanted, 1 + int((free - one) / more + 1e-9))


def frames(e: BaseException) -> list:
    """Where `e` was raised, and where in a worker: file, line and function only. No message."""
    out = [f"{Path(f.filename).name}:{f.lineno} in {f.name}" for f in traceback.extract_tb(e.__traceback__)]
    remote = getattr(e.__cause__, "tb", None)  # a worker's traceback comes back as text
    if isinstance(remote, str):
        out += [f"worker: {Path(file).name}:{line} in {name}"
                for file, line, name in re.findall(r'^  File "(.+)", line (\d+), in (\S+)$', remote, re.M)]
    return out


def describe(e: BaseException) -> str:
    """What may be said about an exception. Another tool's message can hold an account id."""
    if isinstance(e, Failure):
        return str(e)
    if type(e).__name__ in EXPIRED_TYPES or error_code(e) in EXPIRED_CODES:
        return "AWS sign-in expired"
    kind = type(e).__name__
    if isinstance(e, MemoryError) or getattr(e, "winerror", None) == 1455:  # 1455: the paging file is too small
        kind = f"out of memory ({kind})"
    elif kind == "BrokenProcessPool":
        kind = f"a worker process died, often for lack of memory ({kind})"
    tb = e.__traceback__
    if tb is None:
        return kind
    while tb.tb_next:
        tb = tb.tb_next
    return f"{kind} at {Path(tb.tb_frame.f_code.co_filename).name}:{tb.tb_lineno}"


def now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def results_dir(main: Path) -> Path:
    return main / "local_data" / "daily_data_check"


class Counted:
    """An S3 client that only lists and gets, counting what it fetched and noting when each listed key changed."""

    def __init__(self, client):
        self._client, self._lock = client, threading.Lock()
        self.etags = {}  # {key: ETag}, from the listings
        self.objects, self.bytes = 0, 0
        self.modified = {}  # {key: epoch seconds}, from the listings

    def get_paginator(self, name):
        pages, modified, etags = self._client.get_paginator(name), self.modified, self.etags

        class Noting:
            def paginate(self, **kw):
                for page in pages.paginate(**kw):
                    for o in page.get("Contents", []):
                        modified[o["Key"]] = o["LastModified"].timestamp()
                        etags[o["Key"]] = o["ETag"]
                    yield page
        return Noting()

    def get_object(self, **kw):
        obj = self._client.get_object(**kw)
        data = obj["Body"].read()
        with self._lock:
            self.objects += 1
            self.bytes += len(data)
        return {**obj, "Body": io.BytesIO(data)}  # the caches keep the headers and metadata too


def under_pytest() -> bool:
    return "PYTEST_CURRENT_TEST" in os.environ  # set by pytest and inherited by what a test starts


def connect():
    if under_pytest():
        raise Failure("a test may not reach AWS")
    import boto3
    from botocore.config import Config

    import ship
    ship.default_aws_profile(os.environ)
    return boto3.Session().client("s3", region_name=REGION,
                                  config=Config(retries={"mode": "adaptive", "total_max_attempts": 8},
                                                max_pool_connections=FETCHERS * 2))


def connect_votes():
    """The DynamoDB client; connect() has set the profile."""
    if under_pytest():
        raise Failure("a test may not reach AWS")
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
                out.add(fast_json.loads(line).get("start_time"))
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
             stage: str = "prod", want=published, place=None) -> set:
    """users/, mod/, ids/ and then raw/ into `data`, with listing.json. Returns {(slug, start_time)} of the
    runs set aside. `want` picks the users/ and mod/ keys; `place` puts a cached file into `data` (a hard link
    unless given: a caller that writes over `data` must copy)."""
    place = place or link
    import s3_cache
    cache = s3_cache.ObjectCache(bucket, stage, prefixes=("raw/", "users/", "mod/", "ids/"), root=cache_root,
                                 s3=s3, workers=FETCHERS)
    s3.modified.clear()
    # users/ and mod/ before raw/, so the page is never newer than the uploads
    for key, path in {**settled(s3, cache, "users/", want), **settled(s3, cache, "mod/", want),
                      **synced(cache, "ids/")}.items():
        place(path, data.joinpath(*key.split("/")))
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
            place(path, data / "raw" / account / name)
    data.mkdir(parents=True, exist_ok=True)
    (data / "listing.json").write_text(
        json.dumps({k: at for k, at in s3.modified.items() if k.startswith(LISTED)}), encoding="utf-8")
    (data / "aside.json").write_text(json.dumps(held), encoding="utf-8")
    return aside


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
            and not cp.short_compared(rule, checked)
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


def install_ledger(home: Path, say) -> str:
    """Install the download ledger (tools/s3_ledger.py) when missing or out of date, before this check
    downloads anything. Returns why it could not be, or ""."""
    try:
        done = install_s3_ledger.ensure(home / install_s3_ledger.SITE_PACKAGES, cache_home.folder(home))
    except Exception as e:  # noqa: BLE001 - the message can name a path
        return f"the download ledger could not be installed ({type(e).__name__})"
    if done:
        say(done)
    return ""


def download_problem(home: Path, at: dt.datetime) -> str:
    """Repeated downloads in the ledger."""
    try:
        return install_s3_ledger.problem(home / install_s3_ledger.SITE_PACKAGES, (at - LEDGER_WINDOW).timestamp())
    except Exception as e:  # noqa: BLE001 - the message can name a path
        return f"the download ledger could not be read ({type(e).__name__})"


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


def fetch_data(s3, cache_root, work, name, started, say, wait, timings=None, **source):
    """(the data folder, the runs set aside), downloaded again when a deploy started meanwhile."""
    for n in range(DEPLOY_REFETCHES + 1):
        data = work / f"{name}-{n}"
        s3.deploy_seen = False
        began = time.monotonic()
        with step_meter.step(say, "download"):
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
    # what this folder holds: the baseline of a passing check
    (data / "etags.json").write_text(json.dumps(
        {k: v for k, v in s3.etags.items() if k.startswith(("users/", "raw/", "ids/", "mod/"))
         and data.joinpath(*k.split("/")).is_file()}), encoding="utf-8")
    return data, aside


def check(s3, db, work: Path, cache_root: Path, started: dt.datetime, say, workers: int, wait, sleep, *,
          rules: set | None = None, votes: bool = True, budget: float | None = None,
          timings: Counter | None = None, keep: dict | None = None, **source):
    """(checked, passed, found, rules that checked nothing). `wait` returns once nothing else is in the way.
    The defaults are the nightly's: every rule, the votes counted, BUDGET_S, and prod's data (`source` is
    download's bucket and stage). `timings` gets the seconds spent downloading added to "download"."""
    def fetch(name):
        return fetch_data(s3, cache_root, work, name, started, say, wait, timings, **source)

    left = BUDGET_S if budget is None else budget

    def judge(data, names):
        nonlocal left
        began = time.monotonic()
        with step_meter.step(say, "rules"):
            result = cp.check(data, None, names, None, workers, max(left, 0), None, keep)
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
                            if isinstance(k, tuple) and k[0] in (cp.SKIPPED, cp.CRASHED, cp.UNFINISHED,
                                                                 cp.TRACEBACK)})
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


def drop_count(path: Path) -> None:
    """Windows refuses to delete a file another process holds; that must not stop the check."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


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


def arguments(argv):
    ap = argparse.ArgumentParser(description="Check the live published data against the raw uploads")
    ap.add_argument("--no-popup", action="store_true")
    what = ap.add_mutually_exclusive_group()
    what.add_argument("--all", action="store_true", help="every run and rule")
    what.add_argument("--changed", action="store_true", help="only the runs new or changed since the last pass")
    what.add_argument("--runs", nargs="+", metavar="SLUG:TS", help="these runs only")
    what.add_argument("--runs-file", type=Path, help="a file of SLUG:TS, one a line")
    ap.add_argument("--rules", nargs="+", metavar="NAME", help="with --all: only these rules")
    ap.add_argument("--stage", choices=("prod", "gamma"), default="prod", help="with --runs: whose data")
    args = ap.parse_args(argv)
    if args.rules and not args.all:
        ap.error("--rules goes with --all")
    listed = args.runs_file.read_text(encoding="utf-8").split() if args.runs_file else args.runs
    args.listed = None
    if listed is not None:
        args.listed = {}
        for entry in listed:
            slug, _, ts = entry.rpartition(":")
            if not slug or not ts.isdigit():
                ap.error("a run is SLUG:TS")
            args.listed.setdefault(slug, set()).add(int(ts))
        if not args.listed:
            ap.error("the list of runs is empty")
    elif args.stage != "prod":
        ap.error("--stage goes with --runs or --runs-file")
    return args


def main(argv: list | None = None, root: Path = ROOT, client=None, popup=default_popup, workers: int = WORKERS,
         home: Path | None = None, cache_root: Path | None = None, sleep=time.sleep, clock=time.monotonic,
         deploy_lock: Path | None = None, db=None) -> int:
    if under_pytest():  # a test never runs the real check: it brings a made-up client and temp folders
        temp = Path(tempfile.gettempdir()).resolve()
        if client is None or home is None or cache_root is None or not all(
                Path(p).resolve().is_relative_to(temp) for p in (home, cache_root)):
            raise RuntimeError("daily_data_check under pytest needs a fake client and a temp home and cache root")
        if popup is default_popup:
            popup = lambda title, text: print(text)  # noqa: E731
    folder = None
    try:
        argv = list(sys.argv[1:] if argv is None else argv)
        handed = os.environ.pop(RESTARTED, None)  # popped: nothing this check starts is a second start
        handed = None if handed is None else json.loads(handed)
        args = arguments(argv)
        if args.no_popup:
            popup = lambda title, text: print(text)  # noqa: E731
        import worktree_setup
        home = home or worktree_setup.main_checkout(root)
        folder = results_dir(home)
        folder.mkdir(parents=True, exist_ok=True)
        lock = run_lock._Lock(folder / "check.lock")
        began = clock()
        holder = folder / "check.holder"  # what kind of check took the lock last
        while not lock.try_take():
            # a listed check waits its turn, and the others wait out a listed one
            waits = args.listed is not None or (holder.is_file() and holder.read_text(encoding="utf-8") == "listed")
            if not waits or clock() - began >= WAIT_S:
                print("A daily data check is already running; nothing done.")
                return 1
            sleep(POLL_S)
        try:
            holder.write_text("daily" if args.listed is None else "listed", encoding="utf-8")
            def once(handed):
                return run(folder, root, client, popup, workers, home,
                           Path(cache_root or os.environ.get("SMST_S3_CACHE") or cache_home.folder(ROOT)),
                           sleep, clock, deploy_lock or run_lock.lock_dir(root).parent / DEPLOY_LOCK, db, args,
                           handed)

            outcome = once(handed)
            if not isinstance(outcome, Followed):
                return outcome
            last = folder / ("last_runs.json" if args.rules else "last.json")
            before = last.read_bytes() if last.is_file() else None
            lock.drop()  # the second start takes it
            try:
                code = restart(root, argv, outcome)
            except OSError as e:  # run here, with the code in memory
                if not lock.try_take():
                    raise
                why = [outcome.stuck, f"could not start again: {describe(e)}"]
                return once({"stuck": "; ".join(filter(None, why)), "told": outcome.told, "code": outcome.code})
            if code and before == (last.read_bytes() if last.is_file() else None):
                # it died before it could write or show anything
                popup(TITLE, f"Daily data check: error\nCommit: {outcome.commit[:7] or 'unknown'}\n"
                             f"Log: {folder / f'{now():%Y-%m-%d}.log'}")
            return code
        finally:
            lock.drop()
    except BaseException as e:  # noqa: BLE001 - anything unseen would be silent under pythonw
        if isinstance(e, SystemExit) and e.code == 0:  # --help
            raise
        if folder is not None:
            try:
                with open(folder / f"{now():%Y-%m-%d}.log", "a", encoding="utf-8") as log:
                    log.write("".join(f"{x}\n" for x in [f"could not finish: {describe(e)}", *frames(e)]))
            except OSError:
                pass
        popup(TITLE, f"Daily data check: error\ncould not finish: {describe(e)}")
        return 1


def start_for_runs(runs, stage: str = "prod", popen=None, home: Path | None = None) -> bool:
    """Starts a check of `runs` [(slug, start_time)] and does not wait for it: for a tool that just changed
    them. Never raises. False when nothing was started (always under pytest)."""
    if under_pytest():
        return False
    try:
        listed = sorted({f"{slug}:{int(ts)}" for slug, ts in runs})
        if not listed:
            return False
        import worktree_setup
        folder = results_dir(home or worktree_setup.main_checkout(ROOT))
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"runs-{now():%Y%m%d-%H%M%S}-{os.getpid()}.txt"
        path.write_text("\n".join(listed) + "\n", encoding="utf-8")
        (popen or subprocess.Popen)(
            [sys.executable, str(Path(__file__).resolve()), "--runs-file", str(path), "--stage", stage],
            cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as e:  # noqa: BLE001 - a patch that worked must not fail here
        print(f"WARNING: the check of the changed runs was NOT started ({type(e).__name__}). "
              "Run it: python tools/daily_data_check.py --runs SLUG:TS", file=sys.stderr, flush=True)
        return False
    print(f"Started a check of the {len(listed)} changed runs; its result goes to {folder}.", flush=True)
    return True


class Followed(NamedTuple):
    commit: str = ""     # what HEAD is
    stuck: str = ""      # why it could not move to the live commit, or ""
    moved: bool = False  # HEAD changed, so the code in memory is not the code on disk
    told: bool = False   # the popup about an unfinished previous check was shown
    code: str = ""       # the commit the code in memory was read at, for a restart that cannot be launched


def head(root: Path) -> str:
    import daily_tests
    try:
        r = daily_tests.git(root, "rev-parse", "HEAD")
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def follow_live(root: Path, home: Path) -> Followed:
    """Moves its own worktree to the commit live on prod, with current game data; no other task moves it.
    Any other folder is left where it is. Never raises for a failed move: `stuck` says why."""
    import daily_tests
    import whats_at
    root = Path(root)
    before = head(root)
    # a test moves temp folders only
    if daily_tests.wrong_place(root, home) or (
            under_pytest() and not root.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve())):
        return Followed(before)

    def git(*args, check=True):
        try:
            r = daily_tests.git(root, *args)
        except (OSError, subprocess.TimeoutExpired):
            raise Failure(f"git {args[0]} did not run")
        if check and r.returncode:
            raise Failure(f"git {args[0]} failed")
        return r

    stuck, at_data = "", False
    try:
        try:
            live = whats_at.read_stamp("prod")["commit"]
        except whats_at.Unverified as e:  # its text holds the address and the system's words: only these leave it
            got = re.search(r"answered HTTP \d+|did not answer", str(e))
            raise Failure("the live site's build stamp could not be read" + (f" (it {got[0]})" if got else ""))
        if git("status", "--porcelain", "--untracked-files=no").stdout.strip():
            raise Failure("the worktree has uncommitted tracked changes")
        if git("symbolic-ref", "-q", "HEAD", check=False).returncode == 0:
            raise Failure("the worktree has a branch checked out")
        git("fetch", "origin", "main")  # after reading the stamp, so the live commit is here
        git("checkout", "--detach", live)
        at_data = True
        try:
            subprocess.run([daily_tests.python_exe(), str(root / "tools" / "worktree_setup.py")], cwd=root, check=True,
                           capture_output=True, timeout=daily_tests.SETUP_TIMEOUT_S,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            daily_tests.refresh_data(root, home)
        except Exception:  # noqa: BLE001 - its message can name a path
            raise Failure("the game data setup or refresh failed")
    except Exception as e:  # noqa: BLE001 - whatever stops the move, the check still runs
        stuck = describe(e) + ("" if at_data else "; the game data was not refreshed either")
    after = head(root)
    return Followed(after, stuck, after != before)


def restart(root: Path, argv: list, followed: Followed) -> int:
    """The same check again, by the code now on disk. Returns its exit code. The caller holds no lock."""
    handed = json.dumps({"stuck": followed.stuck, "told": followed.told})
    return subprocess.run([sys.executable, str(Path(root) / "tools" / "daily_data_check.py"), *argv], cwd=root,
                          env={**os.environ, RESTARTED: handed}).returncode


FIRST_RUN = "no baseline: checking every run this once, and recording the runs that pass"

NO_SHARES = "no stored not-judged shares: checking every run this once"


def why_full(baseline) -> str:
    """Why the daily check has to check every run, or "" when it need not."""
    if baseline is None:
        return FIRST_RUN
    return "" if baseline.get("shares_complete") else NO_SHARES


def why_again(baseline) -> str:
    """Which rules the daily check runs over every run because their hash moved, or ""."""
    moved = sorted(scoped_check.moved_rules(baseline, scoped_check.rule_hashes(cp.BY_NAME)))
    if not moved:
        return ""
    named = "; ".join(f"{n} ({scoped_check.why_stale(n, baseline)})" for n in moved[:5])
    more = f" and {len(moved) - 5} more" if len(moved) > 5 else ""
    return f"checking these rules over every run, as they changed: {named}{more}"


def scoped(s3, db, work: Path, cache_root: Path, started: dt.datetime, say, workers: int, wait, sleep,
           folder: Path, baseline, args, daily: bool = False) -> tuple:
    """(judge's result, the runs set aside). Totals that fail with runs set aside are judged again."""
    source = {}
    deadline = time.monotonic() + BUDGET_S  # for what is run over every run because its code moved
    if args.stage != "prod":
        import deploy
        source = {"bucket": deploy.DATA_BUCKETS[args.stage], "stage": args.stage}
    for attempt in range(TOTALS_RETRIES + 1):
        data, aside = fetch_data(s3, cache_root, work, f"scoped-{attempt}", started, say, wait, **source)
        if "votes" in cp.BY_NAME and args.listed is None:
            write_votes(db, data, say)
        etags = json.loads((data / "etags.json").read_text(encoding="utf-8"))
        with step_meter.step(say, "rules"):
            result = scoped_check.judge(folder, work / f"judged-{attempt}", data, etags, baseline, args.listed,
                                        workers, link, say, daily, deadline)
        if attempt == TOTALS_RETRIES or not aside or not any(
                f["rule"] in scoped_check.STORED for f in cp.failures(result["found"])):
            return result, aside
        say(f"totals failed with runs set aside; judging again in {TOTALS_WAIT_S} s")
        sleep(TOTALS_WAIT_S)


def full_baseline(folder: Path, data: Path, checked, keep: dict, rules: set | None, workers: int,
                  bad: list = (), broken: set = frozenset(), failed: dict | None = None,
                  judged: dict | None = None, failed_stored: dict | None = None,
                  failed_nameless: dict | None = None, failed_empty: dict | None = None,
                  shares: dict | None = None) -> None:
    """Stores the baseline of an --all check, less its failing runs (scoped_check.settle). With `rules`, which
    the caller gives only for a passing check, moves only those rules' hashes and counts."""
    before = scoped_check.load_baseline(folder)
    names = set(cp.BY_NAME) if rules is None else rules
    seconds = {k[1]: v / max(workers, 1) for k, v in checked.items() if isinstance(k, tuple) and k[0] == cp.SECONDS}
    stored = names & {*scoped_check.STORED, *scoped_check.TALLIED}
    etags = json.loads((data / "etags.json").read_text(encoding="utf-8"))
    index, _ = scoped_check.update(scoped_check.empty_index(), data, etags, workers)
    contribs = scoped_check.build_contribs(index, data, stored, scoped_check.tallies(keep), workers)
    # runs uploaded during the check were set aside: not judged, so not part of the baseline
    for account, runs in json.loads((data / "aside.json").read_text(encoding="utf-8")).items():
        pkey = index["accounts"].get(account) or f"account:{account}"
        for ts in runs:
            contribs.get(pkey, {}).pop(ts, None)
            for month in index["players"].get(pkey, {}).get("months", {}).values():
                month.pop(ts, None)
    if rules is None:
        index.update(agg=scoped_check.aggregate(contribs), hashes=scoped_check.rule_hashes(names),
                     sources=scoped_check.rule_sources(names), seconds=seconds, failed_rules=failed or {},
                     judged=judged or {}, failed_stored=failed_stored or {},
                     failed_nameless=failed_nameless or {}, failed_empty=failed_empty or {},
                     pending=dict((before or {}).get("pending", {})))  # only judged and passed leaves it
        aside = {(index["accounts"].get(a) or f"account:{a}", ts)
                 for a, runs in json.loads((data / "aside.json").read_text(encoding="utf-8")).items() for ts in runs}
        index.update(shares or {})
        scoped_check.settle(index, {k: {ts for ts in scoped_check.all_runs(v) if (k, ts) not in aside}
                                    for k, v in index["players"].items()}, bad, broken)
        scoped_check.save_baseline(folder, index, contribs, fresh=True)
        return
    if before is None:
        return
    redone = (stored - set(scoped_check.TALLIED)) | ({"tally"} if stored & set(scoped_check.TALLIED) else set())
    merged = {}
    for pkey in {*before["players"], *contribs}:
        runs, fresh = scoped_check.load_contrib(folder, pkey), contribs.get(pkey, {})
        merged[pkey] = {}
        for ts in {*runs, *fresh}:
            value = {**{k: v for k, v in runs.get(ts, {}).items() if k not in redone},
                     **{k: v for k, v in fresh.get(ts, {}).items() if k in redone}}
            if value:
                merged[pkey][ts] = value
    before["agg"] = scoped_check.aggregate(merged)
    before["hashes"].update(scoped_check.rule_hashes(names))
    before.setdefault("sources", {}).update(scoped_check.rule_sources(names))
    before["failed_rules"] = failed or {}
    before["judged"] = judged or {}
    before["failed_stored"] = failed_stored or {}
    before["failed_nameless"] = failed_nameless or {}
    before["failed_empty"] = failed_empty or {}
    before.update(shares or {})
    before["seconds"].update(seconds)
    scoped_check.save_baseline(folder, before, merged)


def run(folder, root, client, popup, workers, home, cache_root, sleep, clock, deploy_lock, db, args,
        handed: dict | None = None) -> int | Followed:
    """The check. Returns its exit code, or a Followed when HEAD moved and it has to be started again."""
    global cp
    started = now()
    listed = args.listed is not None
    aside_result = listed or bool(args.rules)  # a partial check leaves the daily result alone
    log_path = folder / f"{started:%Y-%m-%d}.log"
    last = folder / ("last_runs.json" if aside_result else "last.json")
    followed = Followed(head(root), (handed or {}).get("stuck", ""))
    result = {"status": "running", "started": started.isoformat(), "log": str(log_path), "commit": followed.commit}
    before = last.read_bytes() if last.is_file() else None
    try:
        unfinished = json.loads(last.read_text(encoding="utf-8"))["status"] == "running"
    except (OSError, ValueError, KeyError, TypeError):
        unfinished = False
    if previous := previous_result(last):
        result["previous"] = previous
    told = unfinished and not aside_result and not (handed or {}).get("told")
    if told:  # we hold the lock, so whatever wrote that died
        popup(TITLE, f"The previous daily data check did not finish.\nLog: {(previous or {}).get('log', 'none')}")
    scratch = cache_root / "data-check"
    failing, empty, problem, by_rule, note = [], [], "", {}, ""
    repeated, uninstalled = "", ""
    jumped: list = []
    known, test_here = {}, False
    skipped, crashed, unfinished_rules, slow_rules = {}, {}, [], {}
    rules = set(args.rules) if args.rules else None
    mode = "listed" if listed else "all" if args.all else "scoped" if args.changed else "daily"
    judged = None
    remembered_lines: list = []
    unchecked_lines: list = []
    site_lines: list = []
    write_json(last, result)
    with open(log_path, "a", encoding="utf-8") as log:
        def say(line):
            print(line)
            log.write(line + "\n")
            log.flush()

        say(f"--- daily data check ({mode}), {started.isoformat(timespec='seconds')}")
        counted = folder / "json_fallbacks.count"
        drop_count(counted)
        os.environ[fast_json.COUNT_FILE] = str(counted)  # the worker processes add to it
        try:
            if not aside_result:
                uninstalled = install_ledger(home, say)

            def wait():
                wait_for_others(home, deploy_lock, say, sleep, clock)

            wait()
            if not listed and handed is None:  # a second start is already where the first one moved it
                followed = follow_live(root, home)
                if followed.moved:
                    say(f"moved to {followed.commit[:7]}; starting the check again with its code")
                    if followed.stuck:
                        say(f"WARNING: THE MOVE DID NOT COMPLETE: {followed.stuck}")
                    if before is None:
                        last.unlink(missing_ok=True)
                    else:
                        last.write_bytes(before)
                    return followed._replace(told=bool(told or (handed or {}).get("told")), code=result["commit"])
                result["commit"] = followed.commit
            say(f"Commit: {followed.commit[:7] or 'unknown'}")
            code = (handed or {}).get("code")  # set only when the restart could not be launched
            if code is not None:
                say(f"WARNING: {followed.stuck}. THE CHECK'S OWN CODE IS FROM COMMIT {code[:7] or 'unknown'} "
                    f"WHILE THE FOLDER IS AT {followed.commit[:7] or 'unknown'}.")
            elif followed.stuck:
                say(f"WARNING: COULD NOT MOVE TO THE LIVE COMMIT: {followed.stuck}. "
                    f"RUNNING THE CHECK AT COMMIT {followed.commit[:7] or 'unknown'}.")
            import check_published
            cp = check_published
            entries = load_accepted(ACCEPTED)
            if rules and rules - set(cp.BY_NAME):
                raise Failure(f"no such rule: {', '.join(sorted(rules - set(cp.BY_NAME)))}")
            if rules and rules & set(scoped_check.TALLIED):  # their counts are stored as one tally: all or none
                rules |= set(scoped_check.TALLIED) & set(cp.BY_NAME)
            from number_checks import registry
            # read before the rules run, so a file changed while they do still counts as changed
            hashes = registry.ignored_hashes(root, cp.RULES)
            baseline = scoped_check.load_baseline(folder) if args.stage == "prod" else None
            scoped_check.open_rule_cache(folder, read=mode != "all")
            why = (why_full(baseline) if mode == "daily"
                   else FIRST_RUN if mode == "scoped" and baseline is None else "")
            if why:
                mode = "all"
                say(why)
                scoped_check.open_rule_cache(folder, read=False)
            rerun = why_again(baseline) if mode == "daily" else ""
            if rerun:
                say(rerun)
            for line in scoped_check.unsure_lines():
                say(line)
            free = free_commit_gb()
            workers, wanted = fit_workers(workers, mode == "all" or bool(rerun), free), workers
            if free is not None:
                say(f"{free:.1f} GB of memory free, {workers} of {wanted} workers")
            shutil.rmtree(scratch, ignore_errors=True)  # a run that died left its folder
            s3 = Watched(client or connect(), deploy_lock)
            work = scratch / f"{started:%Y%m%d-%H%M%S}"
            if mode == "all":
                keep: dict = {}
                checked, passed, found, empty = check(s3, db, work, cache_root, started, say, workers, wait, sleep,
                                                      rules=rules, votes=rules is None or "votes" in rules,
                                                      keep=keep)
                if rules:
                    empty = [r for r in empty if r in rules]
                say(cp.report(rules or set(cp.BY_NAME), checked, passed, found, check_least=not rules)[0])
                full = sorted(work.glob("first-*"))[-1]
                say(f"read {sum(len(cp.read_gz(p)['runs']) for p in full.glob('users/*/[!_]*.json.gz'))} runs "
                    f"from {sum(p.is_file() for p in full.rglob('*'))} files")
            else:
                judged, aside = scoped(s3, db, work, cache_root, started, say, workers, wait, sleep, folder,
                                       baseline, args, mode == "daily")
                say(f"fetched {s3.objects} objects, {s3.bytes:,} bytes")
                checked, passed, found = judged["checked"], judged["passed"], judged["found"]
                if aside:
                    found = [f for f in found if (f["run"], f["ts"]) not in aside]
                    say(f"set aside {len(aside)} runs uploaded during the check")
                say("read {} runs from {} files".format(*judged["read"]))
                if mode == "daily":  # every site-wide rule ran and every total was compared
                    empty = sorted({*judged["unpassed"], *cp.unchecked(
                        [n for n in scoped_check.STORED if n in cp.BY_NAME], checked, check_least=True)})
                for line in scoped_check.report_lines(judged, baseline, mode == "daily"):
                    if args.stage != "prod" and line.startswith("not checked: "):  # only prod has stored counts
                        line = f"out of scope on {args.stage}: {line.removeprefix('not checked: ').split('. To check:')[0]}"
                    say(line)
                    if line.startswith("not checked: "):
                        unchecked_lines.append(line)
                seen = set()
                for f in cp.failures(found):
                    if f["rule"] not in seen:
                        seen.add(f["rule"])
                        say(f"{f['rule']}: {f['run']} {f['ts'] or ''} {f['field']}: shown "
                            f"{str(f['published'])[:80]}, expected {str(f['expected'])[:80]}")
            unproven = [f for f in cp.stale(found) if not accepted(f, entries)]
            if unproven:
                say(f"could not judge {len(unproven)} rows, {cp.STALE_WHY}: counted as failures")
            bad = [f for f in cp.failures(found) if not accepted(f, entries)] + unproven
            # a failure stays one until what failed is judged again and passes
            if mode == "all" and not rules and baseline and baseline.get("pending"):  # of files now gone
                data = sorted(work.glob("first-*"))[-1]
                etags = json.loads((data / "etags.json").read_text(encoding="utf-8"))
                now_index = scoped_check.update(baseline, data, etags, workers)[0]
                for (pkey, ts), findings in sorted(baseline["pending"].items(), key=repr):
                    if not scoped_check.uploaded(now_index, pkey, ts):
                        bad += [f for f in findings if f not in bad]
            # a per-run or build-wide rule a full check found checking nothing: the daily check does not look
            # again, so it stays failing until a full check clears it
            failed_empty = dict((judged["index"] if judged else baseline or {}).get("failed_empty", {}))
            # the rules run again because they changed, that gave an answer: only these take the new hash
            rejudged: set = set()
            if judged:
                lost = {k[1] for k in checked if isinstance(k, tuple) and k[0] in (cp.SKIPPED, cp.CRASHED,
                                                                                  cp.UNFINISHED)}
                rejudged = judged["changed_rules"] - lost - set(judged["unpassed"]) - set(empty)
                if judged["changed_rules"] & set(scoped_check.TALLIED) - rejudged:
                    rejudged -= set(scoped_check.TALLIED)
                failed_empty = {n: d for n, d in failed_empty.items() if n not in rejudged}
            if judged:
                empty = sorted({*empty, *(n for n in failed_empty if n in cp.BY_NAME)})
            else:
                partly = {k[1] for k in checked if isinstance(k, tuple) and k[0] in (cp.SKIPPED, cp.CRASHED,
                                                                                    cp.UNFINISHED)}
                failed_empty = {n: d for n, d in failed_empty.items()
                                if n not in (rules or set(cp.BY_NAME)) - partly}
                kept_too = scoped_check.per_run_rules() | set(scoped_check.TALLIED)
                failed_empty.update({n: started.date().isoformat() for n in empty if n in kept_too})
            if judged:
                ran, unpassed = judged["again"], judged["unpassed"]
                failed_before = judged["index"].get("failed_rules", {})
            else:
                ran, unpassed = rules or set(cp.BY_NAME), set(empty)
                failed_before = (baseline or {}).get("failed_rules", {})
            skipped, crashed, unfinished_rules = not_run(checked)
            traces: dict = {}  # {frames: rules}
            for key in sorted(k for k in checked if isinstance(k, tuple) and k[0] == cp.TRACEBACK):
                traces.setdefault(key[2], []).append(key[1])
            for trace, names in traces.items():
                say(f"could not run: {', '.join(names)}; traceback: {trace}")
            if any("a worker process died" in why for where in crashed.values() for why in where):
                say("a worker process that died leaves no traceback; lack of memory is the usual reason")
            failed_rules = scoped_check.remember(failed_before, ran, checked, bad,
                                                 unpassed | {*crashed, *unfinished_rules}, set(skipped))
            for name, findings in sorted(failed_rules.items()):
                if name in ran and name in failed_before and not any(f["rule"] == name for f in bad):
                    bad += findings
            stored_before = (judged["index"] if judged else baseline or {}).get("failed_stored", {})
            failed_stored = scoped_check.remember_stored(
                stored_before, checked, bad, unpassed | {*crashed, *unfinished_rules}, set(skipped),
                started.date().isoformat())
            if judged:
                players = set(judged["index"]["players"])
            else:
                data = sorted(work.glob("first-*"))[-1]
                players = {p.name.removesuffix(".json.gz") for p in data.glob("users/[!_]*.json.gz")}
                players |= {f"account:{p.name}" for p in data.glob("raw/*")}
            failed_nameless = scoped_check.remember_nameless(
                (judged["index"] if judged else baseline or {}).get("failed_nameless", {}), players,
                ran, checked, bad, unpassed | {*crashed, *unfinished_rules}, set(skipped),
                started.date().isoformat())
            # rules not judged again still fail; their findings hold no run back (settle below takes `bad`)
            remembered = []
            kept_as = (judged["index"] if judged else baseline or {}).get("judged", {})
            kept = {n: (failed_rules[n], kept_as.get(n, {}).get("date", "unknown"))
                    for n in (judged["kept"] if judged else set(failed_rules) - ran)}
            kept.update({n: (v["findings"], v["date"]) for n, v in failed_stored.items() if not checked[n]})
            kept.update({n: (v["findings"], v["date"]) for n, v in failed_nameless.items() if n not in ran})
            for name, (findings, date) in sorted(kept.items()):
                mine = [f for f in findings if not accepted(f, entries)]
                remembered_lines.append(f"still failing, not judged again: {name}: {len(mine)} findings, "
                                        f"last judged {date}")
                say(remembered_lines[-1])
                if judged:
                    remembered += [f for f in mine if f not in bad]
            if judged and mode != "daily":  # a scoped check says which site-wide rules it leaves unchecked, even on a pass
                site_lines = scoped_check.site_wide_lines(checked, judged["again"], set(kept), judged["stale_stored"])
                for line in site_lines:
                    say(line)
            # a rule that ran over every run is compared alone; the few runs of a scoped check add up
            per_run = {r.name for r in cp.RULES if r.fn and (not rules or r.name in rules)}
            full_rules = per_run if mode == "all" else judged["again"] | judged["changed_rules"]
            shares = not_judged.compare(
                (judged["index"] if judged else baseline) or {},
                not_judged.counts(per_run - {*skipped, *crashed, *unfinished_rules}, checked, found),
                full_rules, not_judged.load_exceptions(), started.date().isoformat())
            if mode == "all" and not rules and not crashed and not unfinished_rules:
                shares["shares_complete"] = True
            jumped = not_judged.lines(shares["share_jumps"])
            for line in jumped:
                say(line)
            note = cp.NO_KEY_PROFILE if any(f["field"] == cp.NO_KEY_PROFILE for f in bad) else ""
            failing = sorted({item(f) for f in [*bad, *remembered]}, key=str)
            by_rule = dict(Counter(x[0] for x in failing))
            say(f"failures: {len(failing)} {by_rule if failing else ''}".rstrip())
            known = {f"{rule}: {reason}": runs for (rule, reason), runs in cp.known_mistakes(found).items()}
            say(f"known mistakes on the site, not alerted: {known or 'none'}")
            if mode == "all" and not rules:
                for rule, reason in gone(checked, found):
                    say(f"{rule}: known mistake no longer seen: {reason}: remove it from the rule")
            slow_rules = slow(checked, workers)
            if slow_rules:
                say(f"slow rules, over {SLOW_S} s: {', '.join(f'{r} {s} s' for r, s in slow_rules.items())}")
            parts = list(jumped)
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
            if not aside_result:
                repeated = uninstalled or download_problem(home, started)
                if repeated:
                    parts.append(repeated)
            problem = ". ".join(parts)
            if problem:
                say(problem)
            if mode in ("all", "daily") and not rules and not crashed and not unfinished_rules:
                write_json(folder / Path(registry.HASHES).name, hashes)
            passing = not (failing or empty or skipped or crashed or unfinished_rules or test_here or jumped)
            broken = {*skipped, *crashed, *unfinished_rules}
            judged_on = None
            if mode == "all":
                full = sorted(work.glob("first-*"))[-1]
                judged_on = scoped_check.judged_as(
                    (baseline or {}).get("judged", {}), ran, checked, scoped_check.rule_hashes(ran),
                    scoped_check.data_stamp(full), started.date().isoformat())
            if mode == "all" and (passing or not rules):
                with step_meter.step(say, "baseline"):
                    full_baseline(folder, sorted(work.glob("first-*"))[-1], checked, keep, rules, workers, bad, broken,
                                  failed_rules, judged_on, failed_stored,
                                  failed_nameless, failed_empty, shares)
                say("baseline stored" if rules is None else "baseline moved for these rules")
            elif mode == "all" and baseline is not None:  # --rules that did not pass moves nothing else
                baseline.update(failed_rules=failed_rules, judged=judged_on, failed_stored=failed_stored,
                                failed_nameless=failed_nameless, failed_empty=failed_empty,
                                share_jumps=shares["share_jumps"])
                scoped_check.hold(baseline, bad, broken | (set(empty) & {*scoped_check.STORED, *scoped_check.TALLIED}))
                scoped_check.save_baseline(folder, baseline, {})
            elif mode in ("scoped", "daily"):
                index = judged["index"]
                contribs = judged["contribs"]
                for name, ts in aside:  # set aside: not judged, so not part of the baseline
                    if ts in contribs.get(name, {}):
                        scoped_check.move(index["agg"], name, ts, contribs[name].pop(ts), -1, judged["owned"])
                    scoped_check.forget(index, name, ts)
                index["seconds"] = baseline["seconds"]
                # a rule's hash moves only once it has judged every run. A rejected one must match no code, not even
                # the old: runs recorded now lack its figures, so reverting the change must still rebuild it
                index["hashes"] = {**baseline["hashes"], **dict.fromkeys(judged["changed_rules"] - rejudged, "rejected"),
                                   **{n: judged["hashes"][n] for n in rejudged}}
                index["sources"] = {**baseline.get("sources", {}), **scoped_check.rule_sources(rejudged)}
                index["failed_empty"] = failed_empty
                index["failed_rules"] = failed_rules
                index["failed_stored"] = failed_stored
                index["failed_nameless"] = failed_nameless
                index.update(shares)
                index["judged"] = scoped_check.judged_as(index.get("judged", {}), judged["again"], checked,
                                                         judged["hashes"], judged["stamp"], started.date().isoformat())
                # a player's failure from a rule run over every run holds all their runs, as in a full check
                looked = {k: set(v) for k, v in judged["chosen"].items()}
                for f in bad:
                    if f["ts"] is None and f["rule"] in judged["changed_rules"] and f["run"] in index["players"]:
                        looked[f["run"]] = scoped_check.all_runs(index["players"][f["run"]])
                scoped_check.settle(index, {k: {ts for ts in v if (k, ts) not in aside}
                                            for k, v in looked.items()}, bad, broken)
                # a total this check could not compare stays to be compared
                index["recheck_totals"] |= bool(judged["stale_stored"])
                with step_meter.step(say, "baseline"):
                    scoped_check.save_baseline(folder, index, contribs)
                say("baseline stored")
        except BaseException as e:  # noqa: BLE001 - SystemExit too: check_published raises it
            problem = f"could not finish: {describe(e)}"
            say(problem)
            if not isinstance(e, Failure):
                for frame in frames(e):
                    say(f"  {frame}")
        finally:
            scoped_check.save_rule_cache()
            shutil.rmtree(scratch, ignore_errors=True)
        verdict = ("error" if problem.startswith("could not finish")
                   else "failed" if failing or empty or skipped or unfinished_rules or test_here or repeated or jumped
                   else "error" if crashed else "not checked" if unchecked_lines else "passed")
        os.environ.pop(fast_json.COUNT_FILE, None)
        say(f"json fallbacks: {counted.stat().st_size if counted.is_file() else 0}")
        drop_count(counted)
        say(f"--- {verdict}")
    result.pop("previous", None)
    write_json(last, {**result, "status": "finished", "finished": now().isoformat(), "verdict": verdict,
                      "mode": mode, "reason": problem,
                      "not_checked": unchecked_lines, "not_judged_again": remembered_lines,
                      "site_wide": site_lines, "failures_by_rule": by_rule,
                      "known_mistakes": known, "skipped": skipped, "crashed": crashed,
                      "unfinished": unfinished_rules, "slow": slow_rules})
    prune(folder)
    shown = folder / "runs" if aside_result else folder
    shown.mkdir(exist_ok=True)
    if verdict == "passed" or followed.stuck:  # a check that could not move is shown every time
        (shown / "shown.json").unlink(missing_ok=True)
    if verdict == "passed" and not followed.stuck:
        return 0
    body = [f"Daily data check: {verdict}"]
    body += [x for x in (problem, note, *unchecked_lines, *remembered_lines, *site_lines) if x]
    if by_rule:
        body.append("Failing runs: " + ", ".join(f"{r} {n}" for r, n in by_rule.items()))
    body += [f"Commit: {followed.commit[:7] or 'unknown'}", f"Log: {log_path}"]
    show_once(shown, [verdict, failing, re.sub(r"\d+", "N", problem), skipped, crashed, unchecked_lines],
              "\n".join(body), popup)
    return 0 if verdict == "passed" else 1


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
        # what a scoped check left out is said with every result, so a pass is not read as covering it
        site = "".join(f" {x}." for x in d.get("site_wide") or [])
        if d.get("verdict") != "passed":
            rules = ", ".join(sorted(d.get("failures_by_rule") or {}))
            return (f"the last daily data check did not pass: {d.get('verdict') or 'no verdict'}"
                    f"{f', failing: {rules}' if rules else ''} ({where}).{site}")
        if at - dt.datetime.fromisoformat(d["finished"]) > STALE_AFTER:
            return f"the last finished daily data check is from {d['finished'][:16]}, over 2 days old ({where}).{site}"
        return f"the last daily data check passed.{site}" if site else ""
    except Exception as e:  # noqa: BLE001 - a warning must never break its caller
        return f"the daily data check result could not be read ({type(e).__name__})."


if __name__ == "__main__":
    from cpu_affinity import avoid_cpu0
    avoid_cpu0()
    sys.exit(main())
