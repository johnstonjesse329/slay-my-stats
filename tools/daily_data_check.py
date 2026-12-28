"""Once a day, check the live published data against the raw uploads. Silent unless something fails.

    python tools/daily_data_check.py [--baseline FILE [--write-baseline]] [--no-popup]

Read only on AWS (list and get, profile AWS_PROFILE, default sms-claude). users/ and ids/ are fetched
into a fresh folder each time, then raw/ through tools/s3_cache.py, all under the S3 cache root,
outside git. Runs uploaded after the start (and in the 15 minutes before it, which may still be
processing) are set aside. tools/check_published.py runs over the result. This is its own result, not
part of the test suite.

Results go to the repo folder's local_data/daily_data_check/: a log per day (the last 14) and
last.json. warning_line() reads it for release.py run. An alert is shown only when a rule fails for a
run that neither tools/daily_data_check_accepted.json nor the --baseline file accounts for, or when
the check could not finish or a rule checked nothing.

The accepted list holds conditions, never runs or players: {"rule", "reason"} and optionally
"version". The baseline is a local file of the runs failing on one day, written by --write-baseline.
tools/install_daily_data_check.ps1 registers the task.
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import io
import json
import os
import re
import shutil
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_published as cp  # noqa: E402
import s3_cache  # noqa: E402
from daily_tests import default_popup, write_json  # noqa: E402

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


def fetch_fresh(s3, prefix: str, folder: Path) -> None:
    """Every object under `prefix` into `folder`, downloaded in parallel."""
    keys = [o["Key"] for page in s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=prefix)
            for o in page.get("Contents", [])]

    def fetch(key):
        parts = key.split("/")
        if "" in parts or ".." in parts or "\\" in key or ":" in key:
            raise Failure(f"a key under {prefix} is not a safe file name")
        path = folder.joinpath(*parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(s3.get_object(Bucket=BUCKET, Key=key)["Body"].read())

    with ThreadPoolExecutor(FETCHERS) as pool:
        list(pool.map(fetch, keys))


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


def download(s3, cache_root: Path, data: Path, started: dt.datetime) -> set:
    """users/, ids/ and then raw/ into `data`. Returns {(slug, start_time)} of the runs set aside."""
    for prefix in ("users/", "ids/"):  # before raw/, so the page is never newer than the uploads
        fetch_fresh(s3, prefix, data)
    cache = s3_cache.ObjectCache(BUCKET, "prod", root=cache_root, s3=s3, workers=FETCHERS)
    cutoff = started.astimezone(dt.timezone.utc) - MARGIN
    aside = set()
    for key, path in cache.sync("raw/").items():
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
        if set(e) - {"rule", "version", "reason"} or e.get("rule") not in cp.BY_NAME or not e.get("reason"):
            raise Failure("an accepted-list entry needs a known rule and a reason, and may only add a version")
    return entries


def accepted(finding: dict, entries: list) -> bool:
    return any(e["rule"] == finding["rule"] and e.get("version") in (None, finding["version"]) for e in entries)


def item(finding: dict) -> tuple:
    """What one failure is about: a run, or for the site totals one figure."""
    return (finding["rule"], finding["run"], finding["ts"] if finding["ts"] is not None else finding["field"])


def load_baseline(path: Path) -> set:
    try:
        return {tuple(x) for x in json.loads(path.read_text(encoding="utf-8"))["failing"]}
    except (OSError, ValueError, KeyError, TypeError):
        raise Failure("the baseline file is missing or unreadable") from None


def outside_git(path: Path, home: Path) -> bool:
    path = path.resolve()
    return not any(r.resolve() in path.parents and r.resolve() / "local_data" not in path.parents
                   for r in (home, ROOT))


# -- Running ------------------------------------------------------------------

def check(s3, work: Path, cache_root: Path, started: dt.datetime, say, workers: int):
    """(checked, passed, found, rules that checked nothing)."""
    counted = Counted(s3)
    try:
        aside = download(counted, cache_root, work, started)
    finally:
        say(f"fetched {counted.objects} objects, {counted.bytes:,} bytes")
    if not (work / "users" / "_stats.json.gz").is_file():
        raise Failure("no published data was fetched")
    checked, passed, found = cp.check(work, None, set(cp.BY_NAME), None, workers)
    if aside:
        found = [f for f in found if (f["run"], f["ts"]) not in aside and f["rule"] != "site_totals"]
        say(f"set aside {len(aside)} runs uploaded during the check; site_totals not judged")
    return checked, passed, found, [r.name for r in cp.RULES if not checked[r.name]]


def prune(folder: Path) -> None:
    for old in sorted(folder.glob("????-??-??.log"))[:-KEEP_LOGS]:
        old.unlink(missing_ok=True)


def main(argv: list | None = None, root: Path = ROOT, client=None, popup=default_popup, workers: int = WORKERS,
         home: Path | None = None, cache_root: Path | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check the live published data against the raw uploads")
    ap.add_argument("--baseline", type=Path, help="local file of the runs already known to fail")
    ap.add_argument("--write-baseline", action="store_true", help="write today's failing runs to --baseline")
    ap.add_argument("--no-popup", action="store_true")
    a = ap.parse_args(argv)
    if a.write_baseline and not a.baseline:
        ap.error("--write-baseline needs --baseline FILE")
    if a.no_popup:
        popup = lambda title, text: print(text)  # noqa: E731

    import run_lock
    import worktree_setup
    home = home or worktree_setup.main_checkout(root)
    if a.baseline and not outside_git(a.baseline, home):
        ap.error("--baseline must be outside git (for example under local_data/)")
    folder = results_dir(home)
    folder.mkdir(parents=True, exist_ok=True)
    lock = run_lock._Lock(folder / "check.lock")
    if not lock.try_take():
        print("A daily data check is already running; nothing done.")
        return 1
    started = now()
    log_path = folder / f"{started:%Y-%m-%d}.log"
    result = {"status": "running", "started": started.isoformat(), "log": str(log_path)}
    cache_root = Path(cache_root or os.environ.get("SMST_S3_CACHE") or s3_cache.DEFAULT_ROOT)
    scratch = cache_root / "data-check"
    new, problem = [], ""
    try:
        write_json(folder / "last.json", result)
        with open(log_path, "a", encoding="utf-8") as log:
            def say(line):
                print(line)
                log.write(line + "\n")
                log.flush()

            say(f"--- daily data check, {started.isoformat(timespec='seconds')}")
            try:
                entries = load_accepted(ACCEPTED)
                baseline = load_baseline(a.baseline) if a.baseline and not a.write_baseline else set()
                shutil.rmtree(scratch, ignore_errors=True)  # a run that died left its folder
                checked, passed, found, empty = check(client or connect(), scratch / f"{started:%Y%m%d-%H%M%S}",
                                                      cache_root, started, say, workers)
                say(cp.report(set(cp.BY_NAME), checked, passed, found)[0])
                failing = [f for f in cp.failures(found) if not accepted(f, entries)]
                empty = [r for r in empty if not any(e["rule"] == r for e in entries)]
                if a.write_baseline:
                    if empty:
                        raise Failure(f"no baseline written, nothing checked by: {', '.join(empty)}")
                    baseline = {item(f) for f in failing}
                    write_json(a.baseline, {"written": started.isoformat(),
                                            "failing": sorted(baseline, key=str)})
                    say(f"baseline written: {len(baseline)} failures")
                new = sorted({item(f) for f in failing} - baseline, key=str)
                remaining = len({item(f) for f in failing} & baseline)
                if a.baseline:
                    say(f"{remaining} baseline failures remain")
                by_rule = dict(Counter(x[0] for x in new))
                say(f"new failures: {len(new)} {by_rule if new else ''}".rstrip())
                result.update(new=by_rule, baseline_remaining=remaining)
                if empty:
                    problem = f"nothing checked: {', '.join(empty)}"
                    say(problem)
            except Exception as e:  # noqa: BLE001 - anything unseen would be silent under pythonw
                # other exceptions can name a file in a private folder: their type and place only
                tb = e.__traceback__
                while tb.tb_next:
                    tb = tb.tb_next
                why = str(e) if isinstance(e, (Failure, RuntimeError)) else f"{type(e).__name__} at line {tb.tb_lineno}"
                problem = f"could not finish: {why}"
                say(problem)
            finally:
                shutil.rmtree(scratch, ignore_errors=True)
            verdict = "error" if problem else "failed" if new else "passed"
            say(f"--- {verdict}")
        write_json(folder / "last.json", {**result, "status": "finished", "finished": now().isoformat(),
                                          "verdict": verdict, "reason": problem})
        prune(folder)
    finally:
        lock.drop()
    if verdict == "passed":
        return 0
    body = [f"Daily data check: {verdict}"]
    if problem:
        body.append(problem)
    if new:
        body.append("New failing runs: " + ", ".join(f"{r} {n}" for r, n in result["new"].items()))
    body.append(f"Log: {log_path}")
    popup("Slay My Stats data check", "\n".join(body))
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
            return ""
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
