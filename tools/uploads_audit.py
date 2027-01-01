"""Audit the live uploads of a time window: what arrived, what was saved, held or refused, and what is missing.

    infra\\.venv\\Scripts\\python.exe tools/uploads_audit.py [--since 24h|90m|<ISO>] [--until <ISO>]
        [--release <ISO>=<sha> ...]

Read-only. The raw uploads and event logs come from the local copy (tools/s3_cache.py, which only downloads new
or changed objects), one filtered CloudWatch read is made per upload/processing log group, one GET per upload
for its result object, and the month files of the players involved go through tools/blob_cache.py. Without
--release, release times are the successful prod rows of local_data/deploy-timings.jsonl (end of each deploy).
The report is on stdout and is the same for the same data; timings are on stderr. Exit 0 no flags, 1 flags.

What "missing" means for a saved run (a run in an upload that is on the player's profile):
  fight log     the upload carried an event log and telemetry/<player>/<start>.json.gz is absent or has fewer events
  turn figures  handler's own code derives rows (or records) from the stored log, and the served run has neither
                them nor a logCut/logUnsettled note
  shop data     the upload carried the mod's shop log and the served run has no shopLog
  help/maps/mods  the upload carried the list and the served run has none
A site .run upload cannot carry a fight log, shop log, help or maps. A run with no shop visit has no shop log.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import gzip
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(HERE), str(ROOT), str(ROOT / "infra" / "lambda" / "ingest")]

import handler  # noqa: E402
import prod_check  # noqa: E402

BUCKET = "slay-my-stats-data"
GROUPS = ("IngestLogGroup", "ModIngestLogGroup", "ProcessLogGroup", "ProcessFailureLogGroup")
PATTERN = " ".join(f'?"{t}"' for t in ("via", "key", "failed", "run_rejected", *prod_check.FAILURE_TERMS))
RESULT_DAYS = 7  # the result objects' lifetime
STAMP = re.compile(r"/(\d{8}T\d{6}Z)-([A-Za-z0-9_-]{16})(\.mod)?\.ndjson\.gz$")


def scrub(text) -> str:
    return re.sub(r"\d{17}", "<id>", str(text))


def clock(t: float) -> str:
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%m-%d %H:%M:%S")


def upload_of(key: str, body: bytes) -> dict:
    """One raw object as the audit reads it."""
    m = STAMP.search(key)
    at = dt.datetime.strptime(m.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc).timestamp()
    runs, unreadable = [], 0
    try:
        for line in handler.iter_upload_lines(body):
            try:
                d = json.loads(line)
                if isinstance(d, dict):
                    runs.append(d)
                else:
                    unreadable += 1
            except ValueError:
                unreadable += 1
    except Exception:  # noqa: BLE001 -- a body that is not gzip'd lines; the result says what the site did
        unreadable += 1
    return {"id": m.group(2), "steam": key.split("/")[1], "route": "mod" if m.group(3) else "site", "at": at,
            "runs": runs, "unreadable": unreadable}


def mod_block(d: dict) -> dict:
    m = d.get("slay_my_stats_mod")
    return m if isinstance(m, dict) else {}


def mod_version(runs: list) -> str:
    found = set()
    for d in runs:
        m = mod_block(d)
        v = m.get("version") or next((x.get("version") for x in m.get("mods") or [] if isinstance(x, dict)
                                      and str(x.get("id", "")).lower() == "slaymystats"), None)
        if v:
            found.add(str(v)[:20])
    return ",".join(sorted(found)) or "?"


def log_of(d: dict) -> list:
    t = d.get("telemetry")
    log = t.get("log") if isinstance(t, dict) else None
    return log if isinstance(log, list) else []


def derive(steam: str, data: dict, stored: dict) -> tuple[bool, bool, bool]:
    """(turn rows, records, cut or unsettled) the current code reads from the stored log."""
    data = {k: v for k, v in data.items() if k not in ("telemetry", "multiplayerIdsShared")}
    parsed = handler.run.parse_run_data(data, steam_id=steam)
    cut, unsettled = {}, []
    final = handler._final_log(stored, parsed)
    rows = handler._measured_rows(stored, parsed, cut=cut, final=final, unsettled=unsettled)
    return bool(rows), bool(handler._run_records(stored, data, steam, final=final)), bool(cut or unsettled)


def why_not_served(data: dict, rejected: dict) -> str | None:
    ts = data.get("start_time")
    if ts in rejected:
        return f"rejected ({rejected[ts]})"
    if handler.unknown_ids(data) or handler.modded.offgame_ids(data):
        return "held"
    if sum(len(a) for a in data.get("map_point_history") or [] if isinstance(a, list)) <= 2:
        return "ended before floor 3"
    return None


def missing(up: dict, data: dict, rec: dict, stored: dict | None, derive_fn) -> tuple[list, list]:
    """(losses, notes) for one saved run of one upload."""
    lost, notes = [], []
    if up["route"] != "mod" and data.get("slay_my_stats_mod") is None:
        return lost, notes
    mod = mod_block(data)
    have = (stored or {}).get("log") or []
    if up["route"] == "mod":
        sent = (handler.clean_telemetry(data.get("telemetry")) or {}).get("log") or [] if log_of(data) else []
        if len(have) < len(sent):
            lost.append("fight log (not stored)" if not have else "fight log (stored copy is shorter)")
        elif not sent and not have:
            notes.append("no fight log sent or stored")
    if have:
        rows, records, explained = derive_fn(up["steam"], data, stored)
        if rows and not rec.get("measured") and not (rec.get("logCut") or rec.get("logUnsettled")):
            lost.append("turn figures")
        if records and not rec.get("records") and not explained:
            lost.append("records")
    if mod.get("shops") and data.get("game_mode") != "blitz" and not rec.get("shopLog"):
        lost.append("shop data")
    for name in ("help", "maps", "mods"):
        if mod.get(name) and not rec.get(name):
            lost.append(name)
    return lost, notes


def parse_logs(events: list) -> dict:
    """events: (seconds, group, message)."""
    out = {"started": {}, "refused": [], "processed": {}, "rejected": {}, "failed": [], "errors": []}
    for t, group, message in sorted(events):
        if any(term in message for term in prod_check.FAILURE_TERMS):
            out["errors"].append((t, group, scrub(message.strip().splitlines()[-1])[:160]))
        try:
            d = json.loads(message[message.index("{"):])
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        if "run_rejected" in d:
            out["rejected"][d["run_rejected"]] = scrub(d.get("reason"))
        elif "failed" in d and isinstance(d["failed"], str):
            m = STAMP.search(d["failed"])
            out["failed"].append((t, m.group(2) if m else "?", scrub(d.get("error"))[:160]))
        elif "key" in d:
            m = STAMP.search(str(d["key"]))
            if m:
                out["processed"][m.group(2)] = (t, d)
        elif d.get("via") in ("mod", "site") and "status" in d:
            if d["status"] != 200:
                out["refused"].append((t, d["via"], d["status"], scrub(d.get("code"))))
            elif "uploadId" in d:
                out["started"][d["uploadId"]] = t
    return out


def audit(uploads: list, results: dict, events: list, served: dict, stored: dict, releases: list,
          known: frozenset | None = None, derive_fn=derive) -> tuple[list[str], int]:
    """(report lines, number of flags). served: {(slug, start): run}; stored: {(steam, start): log doc}."""
    known = handler.known_ids() if known is None else known
    logs = parse_logs(events)
    releases = sorted(releases)

    def release(t):
        return next((sha for at, sha in reversed(releases) if at <= t), "before first listed")

    table = collections.defaultdict(collections.Counter)
    detail, flags, seen = [], [], collections.defaultdict(list)
    absent = collections.Counter()
    for up in sorted(uploads, key=lambda u: (u["at"], u["id"])):
        res = results.get(up["id"]) or (logs["processed"].get(up["id"]) or (0, None))[1]
        slug = (res or {}).get("slug") or "unknown-player"
        version = mod_version(up["runs"]) if up["route"] == "mod" else "-"
        row = table[(release(up["at"]), up["route"], version)]
        row["uploads"] += 1
        row["runs"] += len(up["runs"])
        name = f"{clock(up['at'])} {up['route']} {slug} upload {up['id'][:6]}"
        done = up["id"] in logs["processed"]
        took = logs["processed"][up["id"]][0] - logs["started"].get(up["id"], up["at"]) if done else None
        if took is not None:
            row["timed"] += 1
            row["slowest"] = max(row["slowest"], round(took))
        if res is None:
            flags.append(f"NOT PROCESSED: {name}: no result object and no processing log line")
            continue
        if res.get("status") != "done":
            row["failed"] += 1
            detail.append(f"refused/failed: {name}: {scrub(res.get('error'))}")
            flags.append(f"REFUSED/FAILED: {name}: {scrub(res.get('error'))}")
            continue
        row["added"] += res.get("added", 0)
        row["duplicates"] += res.get("duplicates", 0)
        row["rejected"] += res.get("rejected", 0)
        row["held"] += res.get("held", 0)
        if res.get("rejected"):
            flags.append(f"REFUSED: {name}: {res['rejected']} run(s) rejected {scrub(res.get('rejectedWhy', ''))}")
        if res.get("held"):
            ids = res.get("heldIds") or []
            detail.append(f"held: {name}: {res['held']} run(s), IDs {', '.join(ids)}")
            if ids and known and all(i in known for i in ids):
                flags.append(f"WRONGLY HELD: {name}: every held ID is known to this checkout: {', '.join(ids)}")
        for data in up["runs"]:
            ts = data.get("start_time")
            rec = served.get((slug, ts))
            if rec is None:
                why = why_not_served(data, logs["rejected"])
                if why is None:
                    flags.append(f"NOT ON PROFILE: {name}: run {ts} is not held, rejected or short")
                else:
                    absent[why] += 1
                continue
            row["saved"] += 1
            seen[(slug, ts)].append((up, data))
            lost, notes = missing(up, data, rec, stored.get((up["steam"], ts)), derive_fn)
            for what in notes:
                absent[what] += 1
            if lost:
                row["incomplete"] += 1
                flags.append(f"MISSING: {name}: run {ts}: {', '.join(lost)}")

    lines = ["release | route | mod | uploads | runs sent | saved | added | duplicate | held | rejected | failed"
             " | incomplete | slowest s"]
    for (rel, route, version), c in sorted(table.items()):
        lines.append(" | ".join([rel, route, version] + [str(c[k]) for k in (
            "uploads", "runs", "saved", "added", "duplicates", "held", "rejected", "failed", "incomplete")]
            + [str(c["slowest"]) if c["timed"] else "?"]))
    lines += ["", "releases: " + (", ".join(f"{clock(at)} {sha}" for at, sha in releases) or "none listed")]
    again = {k: v for k, v in seen.items() if len(v) > 1}
    lines.append(f"runs sent more than once in the window: {len(again)}; incomplete runs are flagged below")
    refused = collections.Counter((release(t), via, status, code) for t, via, status, code in logs["refused"])
    lines.append("refused before upload: " + ("; ".join(
        f"{rel} {via} {status} {code} x{n}" for (rel, via, status, code), n in sorted(refused.items())) or "none"))
    lines.append("runs with an expected absence: " + (", ".join(f"{k} x{v}" for k, v in sorted(absent.items()))
                                                       or "none"))
    for t, uid, error in logs["failed"]:
        flags.append(f"PROCESSFAILURE: {clock(t)} upload {uid[:6]}: {error}")
    for t, group, message in logs["errors"]:
        flags.append(f"ERROR LOG: {clock(t)} {group}: {message}")
    got = {u["id"] for u in uploads}
    for uid, t in sorted(logs["started"].items(), key=lambda i: (i[1], i[0])):
        if uid not in got:
            lines.append(f"upload address given, nothing received: {clock(t)} upload {uid[:6]}")
    lines += detail
    if uploads:
        last = max(uploads, key=lambda u: (u["at"], u["id"]))
        res = results.get(last["id"]) or (logs["processed"].get(last["id"]) or (0, {}))[1]
        lines.append(f"last upload: {res.get('slug') or 'unknown-player'} ({last['route']}) {clock(last['at'])} UTC")
    else:
        lines.append("last upload: none in the window")
    lines += ["", f"flags: {len(flags)}"] + flags
    return lines, len(flags)


# -- reading -----------------------------------------------------------------
def main_checkout() -> Path:
    common = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            capture_output=True, text=True, check=True).stdout.strip()
    return Path(common).parent


def deploy_releases(path: Path, since: float, until: float) -> list:
    """Successful prod deploys up to `until`: those in the window and the one in force at its start."""
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            d = json.loads(line)
            if d["stage"] == "prod" and d["failed_step"] is None:
                rows.append((prod_check.parse_ts(d["ts"]).timestamp(), d["commit"][:7]))
        except (ValueError, KeyError, TypeError):
            continue
    rows.sort()
    before = [r for r in rows if r[0] <= since]
    return before[-1:] + [r for r in rows if since < r[0] <= until]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--since", default="24h")
    ap.add_argument("--until")
    ap.add_argument("--release", action="append", default=[], metavar="ISO=sha")
    args = ap.parse_args(argv)
    os.environ.setdefault("AWS_PROFILE", "sms-claude")
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-west-2")
    now = dt.datetime.now(dt.timezone.utc)
    until = prod_check.parse_since(args.until, now) if args.until else now
    since = prod_check.parse_since(args.since, now)
    lo, hi = since.timestamp(), until.timestamp()

    import boto3
    import blob_cache
    import s3_cache

    start = time.monotonic()
    took = {}

    def timed(name, fn):
        t = time.monotonic()
        try:
            return fn()
        finally:
            took[name] = time.monotonic() - t

    prod_check.connect()
    ctx = prod_check.Ctx(since=since, now=until, today=now)
    cache = s3_cache.ObjectCache(BUCKET, "prod", s3=boto3.client("s3"))

    def sync():
        out = {}
        for prefix in ("raw/", "telemetry/"):
            out[prefix] = cache.sync(prefix)
            print(cache.describe(), file=sys.stderr)
        return out

    def read_logs():
        names = [ctx.prod_group(g) for g in GROUPS]
        found = prod_check.side_by_side(lambda n: ctx.filter_events(n, PATTERN), names)
        return [(e["timestamp"] / 1000, g, e["message"]) for g, es in zip(GROUPS, found) for e in es]

    with ThreadPoolExecutor(3) as pool:
        synced = pool.submit(timed, "sync", sync)
        logged = pool.submit(timed, "logs", read_logs)
        health = pool.submit(timed, "metrics", lambda: prod_check.check_lambda(ctx))
        paths, events = synced.result(), logged.result()
        health = health.result()

    uploads = timed("parse", lambda: [upload_of(k, p.read_bytes()) for k, p in sorted(paths["raw/"].items())
                                      if STAMP.search(k) and lo <= upload_of_time(k) <= hi])
    store = blob_cache.attach(handler.S3Store(BUCKET))

    def result_of(up):
        got = store.get(handler.result_key(up["id"]))
        return up["id"], handler._unpack(got[0]) if got else None

    def reads():
        with ThreadPoolExecutor(8) as pool:
            results = {k: v for k, v in pool.map(result_of, uploads) if v}
        processed = parse_logs(events)["processed"]
        months = set()
        for up in uploads:
            res = results.get(up["id"]) or (processed.get(up["id"]) or (0, {}))[1]
            for d in up["runs"]:
                if res.get("slug") and isinstance(d.get("start_time"), int):
                    months.add((res["slug"], handler.month_of(d["start_time"])))
        served = {}
        with ThreadPoolExecutor(8) as pool:
            for (slug, _), got in zip(sorted(months), pool.map(
                    lambda m: store.get(handler.month_key(*m)), sorted(months))):
                for r in handler._unpack(got[0])["runs"] if got else []:
                    served[(slug, r["ts"])] = r
        return results, served

    results, served = timed("results and months", reads)
    stored = {}
    for up in uploads:
        for d in up["runs"]:
            path = paths["telemetry/"].get(handler.telemetry_key(up["steam"], d.get("start_time")))
            if path:
                stored[(up["steam"], d["start_time"])] = handler._unpack(path.read_bytes())

    if args.release:
        releases = [(prod_check.parse_ts(a).timestamp(), s) for a, s in (r.split("=", 1) for r in args.release)]
        source = "--release"
    else:
        releases = deploy_releases(main_checkout() / "local_data" / "deploy-timings.jsonl", lo, hi)
        source = "local_data/deploy-timings.jsonl (successful prod deploys, end time)"
    lines, flags = timed("checks", lambda: audit(uploads, results, events, served, stored, releases))

    print(f"uploads {prod_check.iso(since)} to {prod_check.iso(until) if args.until else 'now'} UTC")
    print(f"release times from {source}")
    if lo < now.timestamp() - RESULT_DAYS * 86400:
        print(f"window is older than {RESULT_DAYS} days: result objects have expired, statuses come from logs only")
    print("\n".join(lines))
    status, evidence = health[0], health[1]
    print(f"Lambda errors/throttles: {status}: {evidence}")
    print("queue or dead letter: the stack has none; a failed processing event goes to ProcessFailure (above)")
    total = time.monotonic() - start
    print(f"sync {took['sync']:.1f}s; audit (everything else) {total - took['sync']:.1f}s; total {total:.1f}s; "
          + ", ".join(f"{k} {v:.1f}s" for k, v in sorted(took.items(), key=lambda i: -i[1]))
          + " (sync, logs and metrics run side by side)", file=sys.stderr)
    return 1 if flags or status != prod_check.PASS else 0


def upload_of_time(key: str) -> float:
    return dt.datetime.strptime(STAMP.search(key).group(1), "%Y%m%dT%H%M%SZ").replace(
        tzinfo=dt.timezone.utc).timestamp()


if __name__ == "__main__":
    sys.exit(main())
