"""Once a day, check the live published data against the raw uploads. Silent unless something fails.

    python tools/daily_data_check.py [--no-popup]

Read only on AWS (list and get, profile AWS_PROFILE, default sms-claude). Only what check_published reads
is fetched (users/<slug>/<month> files, users/_stats.json.gz, ids/, raw/), through tools/s3_cache.py under
the S3 cache root, outside git, so unchanged files are not fetched again. users/ is listed again after the
download until nothing changed in between. Runs uploaded after the start (and in the 15 minutes before it,
which may still be processing) are set aside. site_totals is always judged, and judged again after a wait
if it fails while a run was set aside. The check waits for the daily test run and for a deploy to end.
This is its own result, not part of the test suite.

Results go to the repo folder's local_data/daily_data_check/: a log per day (the last 14) and last.json.
warning_line() reads it for release.py run. An alert is shown when a rule fails for a run that
tools/daily_data_check_accepted.json does not account for, when a rule checked nothing, or when the check
could not finish; the same set of failures is shown once. Only the tool's own messages are logged: any
other exception may name an account, so its type and place only.

The accepted list holds conditions: {"rule", "version", "field", "reason"}. An entry may also name one run by
"start_time" (int), never a player: it then matches that run alone, and each check logs it as known, or as no
longer needed once it matches nothing.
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

cp = None  # check_published, imported only once the daily tests and any deploy are done with the worktree

BUCKET, REGION = "slay-my-stats-data", "us-west-2"
ACCEPTED = ROOT / "tools" / "daily_data_check_accepted.json"
KEEP_LOGS = 14
FETCHERS = 8
WORKERS = 6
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
TITLE = "Slay My Stats data check"
EXPIRED_TYPES = {"UnauthorizedSSOTokenError", "SSOTokenLoadError", "TokenRetrievalError"}
EXPIRED_CODES = {"ExpiredToken", "ExpiredTokenException", "RequestExpired"}


def error_code(e: BaseException) -> str:
    response = getattr(e, "response", None)
    return response.get("Error", {}).get("Code", "") if isinstance(response, dict) else ""


def describe(e: BaseException) -> str:
    """What may be said about an exception. Another tool's message can hold an account id."""
    if isinstance(e, Failure) or (cp is not None and isinstance(e, cp.PlayerCheckFailed)):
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
    """An S3 client that only lists and gets, counting what it fetched."""

    def __init__(self, client):
        self._client, self._lock = client, threading.Lock()
        self.objects, self.bytes = 0, 0

    def get_paginator(self, name):
        return self._client.get_paginator(name)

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


def published(key: str) -> bool:
    """The users/ files check_published reads."""
    return key == "users/_stats.json.gz" or bool(MONTH_KEY.fullmatch(key))


def etags(s3, prefix: str, want) -> dict:
    return {o["Key"]: o["ETag"] for page in s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=prefix)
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
        if etags(s3, prefix, want) == cache.last_etags:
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


def download(s3, cache_root: Path, data: Path, started: dt.datetime) -> set:
    """users/, ids/ and then raw/ into `data`. Returns {(slug, start_time)} of the runs set aside."""
    import s3_cache
    cache = s3_cache.ObjectCache(BUCKET, "prod", prefixes=("raw/", "users/", "ids/"), root=cache_root, s3=s3,
                                 workers=FETCHERS)
    # users/ before raw/, so the page is never newer than the uploads
    for key, path in {**settled(s3, cache, "users/", published), **synced(cache, "ids/")}.items():
        link(path, data.joinpath(*key.split("/")))
    cutoff = started.astimezone(dt.timezone.utc) - MARGIN
    aside = set()
    for key, path in synced(cache, "raw/").items():
        _, account, name = key.split("/", 2)
        stamp = UPLOADED.match(name)
        if stamp and dt.datetime.strptime(stamp[1], "%Y%m%dT%H%M%S").replace(tzinfo=dt.timezone.utc) > cutoff:
            idf = data / "ids" / f"{account}.json.gz"
            slug = cp.read_gz(idf).get("slug") if idf.is_file() else None
            aside |= {(slug or "no-profile", ts) for ts in late_runs(path)}
        else:
            link(path, data / "raw" / account / name)
    return aside


# -- What counts --------------------------------------------------------------

def load_accepted(path: Path) -> list:
    entries = json.loads(path.read_text(encoding="utf-8"))["accepted"]
    for e in entries:
        if (set(e) - {"start_time"} != {"rule", "version", "field", "reason"} or e["rule"] not in cp.BY_NAME
                or not all(e.values()) or type(e.get("start_time", 0)) is not int):
            raise Failure("an accepted-list entry needs a known rule, a version, a field and a reason, "
                          "and may name a start_time, only")
    return entries


def accepted(finding: dict, entries: list) -> bool:
    return any(matches(e, finding) for e in entries)


def matches(entry: dict, finding: dict) -> bool:
    return (all(entry[k] == finding[k] for k in ("rule", "version", "field"))
            and ("start_time" not in entry or entry["start_time"] == finding["ts"]))


def known_lines(failures: list, entries: list) -> list:
    """A line for each entry that names a run: still known, or no longer needed."""
    return [f"{'known' if any(matches(e, f) for f in failures) else 'no longer needed'}: "
            f"{e['rule']} {e['start_time']}: {e['reason']}" for e in entries if "start_time" in e]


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


def check(s3, work: Path, cache_root: Path, started: dt.datetime, say, workers: int, wait, sleep):
    """(checked, passed, found, rules that checked nothing). `wait` returns once nothing else is in the way."""
    def fetch(name):
        for n in range(DEPLOY_REFETCHES + 1):
            data = work / f"{name}-{n}"
            s3.deploy_seen = False
            aside = download(s3, cache_root, data, started)
            s3.look()
            if not s3.deploy_seen:
                break
            if n == DEPLOY_REFETCHES:
                raise Failure("deploys kept interrupting the download")
            say("a deploy started during the download; fetching again")
            wait()
        if not (data / "users" / "_stats.json.gz").is_file():
            raise Failure("no published data was fetched")
        return data, aside

    try:
        data, aside = fetch("first")
        checked, passed, found = cp.check(data, None, set(cp.BY_NAME), None, workers)
        for n in range(1, TOTALS_RETRIES + 1):
            if not aside or not any(f["rule"] == "site_totals" for f in cp.failures(found)):
                break
            say(f"site_totals failed with runs set aside; judging again in {TOTALS_WAIT_S} s")
            sleep(TOTALS_WAIT_S)
            data, more = fetch(f"totals-{n}")
            aside |= more
            again = cp.check(data, None, {"site_totals"}, None, workers)
            checked["site_totals"], passed["site_totals"] = again[0]["site_totals"], again[1]["site_totals"]
            found = [f for f in found if f["rule"] != "site_totals"] + again[2]
    finally:
        say(f"fetched {s3.objects} objects, {s3.bytes:,} bytes")
    if aside:
        found = [f for f in found if (f["run"], f["ts"]) not in aside]
        say(f"set aside {len(aside)} runs uploaded during the check")
    return checked, passed, found, [r.name for r in cp.RULES if not checked[r.name]]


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
         deploy_lock: Path | None = None) -> int:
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
                       sleep, clock, deploy_lock or run_lock.lock_dir(root).parent / DEPLOY_LOCK)
        finally:
            lock.drop()
    except BaseException as e:  # noqa: BLE001 - anything unseen would be silent under pythonw
        if isinstance(e, SystemExit) and e.code == 0:  # --help
            raise
        popup(TITLE, f"Daily data check: error\ncould not finish: {describe(e)}")
        return 1


def run(folder, root, client, popup, workers, home, cache_root, sleep, clock, deploy_lock) -> int:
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
    exact = False  # the problem's digits tell one failure from another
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
            shutil.rmtree(scratch, ignore_errors=True)  # a run that died left its folder
            checked, passed, found, empty = check(Watched(client or connect(), deploy_lock),
                                                  scratch / f"{started:%Y%m%d-%H%M%S}", cache_root, started, say,
                                                  workers, wait, sleep)
            say(cp.report(set(cp.BY_NAME), checked, passed, found)[0])
            for line in known_lines(cp.failures(found), entries):
                say(line)
            bad = [f for f in cp.failures(found) if not accepted(f, entries)]
            note = cp.NO_KEY_PROFILE if any(f["field"] == cp.NO_KEY_PROFILE for f in bad) else ""
            failing = sorted({item(f) for f in bad}, key=str)
            by_rule = dict(Counter(x[0] for x in failing))
            say(f"failures: {len(failing)} {by_rule if failing else ''}".rstrip())
            if empty:
                problem = f"nothing checked: {', '.join(empty)}"
                say(problem)
        except BaseException as e:  # noqa: BLE001 - SystemExit too: check_published raises it
            problem = f"could not finish: {describe(e)}"
            exact = cp is not None and isinstance(e, cp.PlayerCheckFailed)
            say(problem)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        verdict = "error" if problem.startswith("could not") else "failed" if failing or empty else "passed"
        say(f"--- {verdict}")
    result.pop("previous", None)
    write_json(last, {**result, "status": "finished", "finished": now().isoformat(), "verdict": verdict,
                      "reason": problem, "failures_by_rule": by_rule})
    prune(folder)
    if verdict == "passed":
        (folder / "shown.json").unlink(missing_ok=True)
        return 0
    body = [f"Daily data check: {verdict}"]
    body += [x for x in (problem, note) if x]
    if by_rule:
        body.append("Failing runs: " + ", ".join(f"{r} {n}" for r, n in by_rule.items()))
    body.append(f"Log: {log_path}")
    show_once(folder, [verdict, failing, problem if exact else re.sub(r"\d+", "N", problem)], "\n".join(body), popup)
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
            return f"the last daily data check did not pass: {d.get('verdict') or 'no verdict'} ({where})."
        if at - dt.datetime.fromisoformat(d["finished"]) > STALE_AFTER:
            return f"the last finished daily data check is from {d['finished'][:16]}, over 2 days old ({where})."
        return ""
    except Exception as e:  # noqa: BLE001 - a warning must never break its caller
        return f"the daily data check result could not be read ({type(e).__name__})."


if __name__ == "__main__":
    from cpu_affinity import avoid_cpu0
    avoid_cpu0()
    sys.exit(main())
