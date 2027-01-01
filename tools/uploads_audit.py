"""Audit the live uploads of a time window: what arrived, what was saved, held or refused, and what is missing.

    infra\\.venv\\Scripts\\python.exe tools/uploads_audit.py [--since 24h|90m|<ISO>] [--until <ISO>]
        [--release <ISO>=<sha> ...]

Read-only. The raw uploads and event logs come from the local copy (tools/s3_cache.py, which only downloads new
or changed objects), one listing of raw/ for the times the objects arrived, one filtered CloudWatch read per
upload/processing log group, one GET per upload for its result object, and the month files and profile summaries
of the players involved through tools/blob_cache.py. The report is on stdout and is the same for the same data;
timings are on stderr. Exit 0 no flags, 1 flags.

The uploads are the raw/ objects plus the processing log lines (a failed upload's raw object is deleted).
An upload's time is the raw object's LastModified, else its processing log line; the key's stamp is only when
the upload address was issued.

Without --release, each successful prod cdk deploy in local_data/deploy-timings.jsonl is dated by the stack's
event for the upload processing function (read from CloudFormation), else by the end of its cdk deploy step.

A run is "saved" when its month file holds it and the profile summary lists it. What "missing" means for a saved
run, judged against every local raw copy the player sent of it and the stored event log:
  fight log     a copy carried an event log and the stored one is absent or shorter; or a mod run with fights
                has none at all
  turn figures  handler.log_figures reads floors from the stored log that the served run neither has nor
                excuses (logCut / logUnsettled, floor by floor); or the log cannot be read
  shop data     a copy's shop log settles or refuses a visit and the served run has no shopLog; a mod that logs
                shops sent none for a run with a shop visit; or the served shopLog used no visit
  help/maps/mods  a copy carried the list and the served run has none
A shopLog that went because a later site upload replaced the run is listed, not flagged: that is the design.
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
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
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
STACK = "SlayMyStatsStack"
SHOP_LOG_MOD = (0, 0, 23)  # the first mod version that sends "shops"
ROUTINE_REFUSALS = (429,)  # rate limits
START = re.compile(rb'"start_time"\s*:\s*(\d+)')
WORKERS = 8  # processes for the per-file and per-run work
STAMP = re.compile(r"/(\d{8}T\d{6}Z)-([A-Za-z0-9_-]{16})(\.mod)?\.ndjson\.gz$")


def scrub(text) -> str:
    return re.sub(r"\d{17}", "<id>", str(text))


def clock(t: float) -> str:
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%m-%d %H:%M:%S")


def upload_of(key: str, body: bytes, at: float | None = None) -> dict:
    """One raw object as the audit reads it."""
    m = STAMP.search(key)
    at = upload_of_time(key) if at is None else at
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
            "runs": runs, "unreadable": unreadable, "raw": True}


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


def derive(steam: str, data: dict, stored: dict) -> tuple[set, bool, bool]:
    """(floors with turn figures, records, cut or unsettled) the current code reads from the stored log.
    Raises on a log that cannot be read."""
    data = {k: v for k, v in data.items() if k not in ("telemetry", "multiplayerIdsShared")}
    parsed = handler.run.parse_run_data(data, steam_id=steam)
    rows, records, cut, unsettled = handler.log_figures(stored, parsed)
    return {row.get("floor") for row in rows}, bool(records), bool(cut or unsettled)


def why_not_served(data: dict, rejected: dict) -> str | None:
    ts = data.get("start_time")
    if ts in rejected:
        return f"rejected ({rejected[ts]})"
    if handler.unknown_ids(data) or handler.modded.offgame_ids(data):
        return "held"
    if sum(len(a) for a in data.get("map_point_history") or [] if isinstance(a, list)) <= 2:
        return "ended before floor 3"
    return None


def sent_events(data: dict) -> int:
    return len((handler.clean_telemetry(data.get("telemetry")) or {}).get("log") or []) if log_of(data) else 0


def has_fights(data: dict) -> bool:
    return any(isinstance(n, dict) and (n.get("map_point_type") in ("monster", "elite", "boss")
               or any(isinstance(r, dict) and r.get("monster_ids") for r in n.get("rooms") or []))
               for act in data.get("map_point_history") or [] if isinstance(act, list) for n in act)


def seat_of(data: dict, steam: str) -> int:
    return handler.run.local_player_index(data, steam)


def settles_shops(data: dict, steam: str) -> bool:
    """Whether this copy's shop log gives the run a shopLog."""
    visits, refused = handler.run.shop_balance.logged_visits(data, seat_of(data, steam))
    return bool(visits or refused)


def shop_visit(data: dict, steam: str) -> bool:
    """Whether the run file has a shop visit the mod logs, by logged_visits' own exclusions."""
    seat = seat_of(data, steam)
    nodes = sum(len(a) for a in data.get("map_point_history") or [] if isinstance(a, list))
    asked = {**data, "slay_my_stats_mod": {"shops": [{"seat": seat, "floor": i + 1} for i in range(nodes)]}}
    visits, refused = handler.run.shop_balance.logged_visits(asked, seat)
    return bool(visits) or any(why not in ("the floor is not a shop", "the run file has no record of the player there")
                               for why in refused)


def logs_shops(version) -> bool:
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", str(version or ""))
    return bool(m) and tuple(map(int, m.groups())) >= SHOP_LOG_MOD


def missing(steam: str, copies: list, rec: dict, stored: dict | None, derive_fn) -> tuple[list, list]:
    """(losses, notes) for one served run. copies: [(at, route, data)] of every raw copy of it, oldest first."""
    lost, notes = [], []
    mine = [d for _, route, d in copies if route == "mod" or d.get("slay_my_stats_mod") is not None]
    sent = [sent_events(d) for _, _, d in copies]
    best = max(sent, default=0)
    have = (stored or {}).get("log")
    if stored and stored.get("unreadable"):
        lost.append(f"log unreadable ({stored['unreadable']})")
    elif best > len(have or []):
        lost.append("fight log (not stored)" if not have else "fight log (stored copy is shorter)")
    elif not stored and any(has_fights(d) for d in mine) and not any(d.get("telemetry") for d in mine):
        lost.append("fight log (none sent or stored, the run has fights)")
    if isinstance(have, list) and have and copies:
        base = copies[sent.index(best)][2] if best else copies[-1][2]
        try:
            floors, records, explained = derive_fn(steam, base, stored)
        except Exception as e:  # noqa: BLE001 -- the finding is that it cannot be read
            lost.append(f"log unreadable ({type(e).__name__})")
        else:
            excused = set(rec.get("logUnsettled") or ()) | {(rec.get("logCut") or {}).get("floor")}
            gone = floors - {row.get("floor") for row in rec.get("measured") or []} - excused
            if gone:
                lost.append("turn figures (floors " + ", ".join(map(str, sorted(gone))) + ")")
            if records and not rec.get("records") and not (explained or rec.get("logCut") or rec.get("logUnsettled")):
                lost.append("records")
    shops = rec.get("shopLog")
    if shops and not shops.get("used") and shops.get("fallback"):
        lost.append(f"shop log unused ({shops['fallback']} visit(s) fell back to the replay)")
    if not shops:
        if any(settles_shops(d, steam) for d in mine):
            if copies[-1][1] == "site":
                notes.append("shopLog dropped by a later site upload")
            else:
                lost.append("shop data")
        elif (not any("shops" in mod_block(d) for d in mine)
              and any(logs_shops(mod_block(d).get("version")) and shop_visit(d, steam) for d in mine)):
            lost.append("shop data (the mod sent no shop log for a shop visit)")
    for name in ("help", "maps", "mods"):
        if any(mod_block(d).get(name) for d in mine) and not rec.get(name):
            lost.append(name)
    return lost, notes


def parse_logs(events: list) -> dict:
    """events: (seconds, group, message[, log stream]). A rejected run is tied to the upload whose processing line
    is the next one in the same stream (an invocation logs both, and a stream runs one at a time)."""
    out = {"started": {}, "refused": [], "processed": {}, "keys": {}, "rejected": {}, "failed": [], "errors": []}
    pending = collections.defaultdict(dict)  # stream -> {start time: reason}
    for t, group, message, *rest in sorted(events, key=lambda e: e[0]):
        stream = (group, rest[0]) if rest and rest[0] else None
        if any(term in message for term in prod_check.FAILURE_TERMS):
            out["errors"].append((t, group, scrub(message.strip().splitlines()[-1])[:160]))
            pending.pop(stream, None)
        try:
            d = json.loads(message[message.index("{"):])
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        if "run_rejected" in d:
            if stream:
                pending[stream][d["run_rejected"]] = scrub(d.get("reason"))
        elif "failed" in d and isinstance(d["failed"], str):
            m = STAMP.search(d["failed"])
            out["failed"].append((t, m.group(2) if m else "?", scrub(d.get("error"))[:160]))
            if m:
                out["keys"][m.group(2)] = (t, d["failed"])
        elif "key" in d:
            m = STAMP.search(str(d["key"]))
            if m:
                uid = m.group(2)
                out["keys"][uid] = (t, str(d["key"]))
                if "status" in d or uid not in out["processed"]:
                    out["processed"][uid] = (t, d)
                if stream in pending:
                    out["rejected"][(uid, str(d["key"]).split("/")[1])] = pending.pop(stream)
        elif d.get("via") in ("mod", "site") and "status" in d:
            if d["status"] != 200:
                out["refused"].append((t, d["via"], d["status"], scrub(d.get("code"))))
            elif "uploadId" in d:
                out["started"][d["uploadId"]] = t
    return out


def audit(uploads: list, results: dict, events: list, served: dict, stored: dict, releases: list,
          known: frozenset | None = None, derive_fn=derive, profiles: dict | None = None,
          copies: dict | None = None, received: set = frozenset(), mapper=map) -> tuple[list[str], int]:
    """(report lines, number of flags). served: {(slug, start): run}; stored: {(steam, start): log doc};
    profiles: {slug: start times its summary lists} (None: not checked); copies: {(steam, start): [(at, route,
    data)]} of every raw copy (None: those in `uploads`); received: upload IDs of all raw objects."""
    known = handler.known_ids() if known is None else known
    logs = parse_logs(events)
    releases = sorted(releases)
    have = {u["id"] for u in uploads} | set(received)
    uploads = uploads + [{"id": uid, "steam": key.split("/")[1], "route": "mod" if ".mod." in key else "site",
                          "at": t, "runs": [], "unreadable": 0, "raw": False}
                         for uid, (t, key) in logs["keys"].items() if uid not in have]
    if copies is None:
        copies = collections.defaultdict(list)
        for up in sorted(uploads, key=lambda u: (u["at"], u["id"])):
            for d in up["runs"]:
                copies[(up["steam"], d.get("start_time"))].append((up["at"], up["route"], d))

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
        gone = "" if up["raw"] else " (no raw file)"
        if res is None:
            flags.append(f"NOT PROCESSED: {name}: no result object and no processing log line{gone}")
            continue
        if res.get("status") != "done":
            row["failed"] += 1
            detail.append(f"refused/failed: {name}: {scrub(res.get('error'))}{gone}")
            flags.append(f"REFUSED/FAILED: {name}: {scrub(res.get('error'))}{gone}")
            continue
        if not up["raw"]:
            flags.append(f"RAW FILE MISSING: {name}: processed, but raw/ has no object")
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
        rejected = logs["rejected"].get((up["id"], up["steam"]), {}) if res.get("rejected") else {}
        for data in up["runs"]:
            ts = data.get("start_time")
            rec = served.get((slug, ts))
            if rec is None:
                why = why_not_served(data, rejected)
                if why is None:
                    flags.append(f"NOT ON PROFILE: {name}: run {ts} is not held, rejected or short")
                else:
                    absent[why] += 1
                continue
            if profiles is not None and ts not in profiles.get(slug, ()):
                flags.append(f"NOT ON PROFILE: {name}: run {ts} has a month record the profile summary does not list")
                continue
            row["saved"] += 1
            seen[(slug, ts)].append((up, row, name))

    dropped = []
    order = sorted(seen.items(), key=lambda i: (i[1][-1][0]["at"], str(i[0])))
    asked = [(sends[-1][0]["steam"], copies.get((sends[-1][0]["steam"], ts)) or [], served[(slug, ts)],
              stored.get((sends[-1][0]["steam"], ts)), derive_fn) for (slug, ts), sends in order]
    for ((slug, ts), sends), (lost, notes) in zip(order, mapper(missing, *zip(*asked)) if asked else ()):
        up, row, name = sends[-1]
        dropped += [f"{what} (current design): {name}: run {ts}" for what in notes]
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
    for via, label in (("mod", "mod requests refused"), ("site", "site upload requests refused")):
        found = sorted((rel, status, code, n) for (rel, v, status, code), n in refused.items() if v == via)
        lines.append(f"{label}: " + ("; ".join(f"{rel} {status} {code} x{n}" for rel, status, code, n in found)
                                     or "none"))
        flags += [f"{label.upper()}: {rel} {status} {code} x{n}" for rel, status, code, n in found
                  if status >= 400 and status not in ROUTINE_REFUSALS]
    lines.append("runs with an expected absence: " + (", ".join(f"{k} x{v}" for k, v in sorted(absent.items()))
                                                       or "none"))
    for t, uid, error in logs["failed"]:
        flags.append(f"PROCESSFAILURE: {clock(t)} upload {uid[:6]}: {error}")
    for t, group, message in logs["errors"]:
        flags.append(f"ERROR LOG: {clock(t)} {group}: {message}")
    got = have | set(logs["keys"])
    for uid, t in sorted(logs["started"].items(), key=lambda i: (i[1], i[0])):
        if uid not in got:
            lines.append(f"upload address given, nothing received: {clock(t)} upload {uid[:6]}")
    lines += detail + dropped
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


def cdk_deploys(path: Path) -> list:
    """(started, cdk deploy step's end, sha) of each prod deploy whose cdk deploy step succeeded, oldest first."""
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            d = json.loads(line)
            steps = d["steps"]
            i = next((i for i, s in enumerate(steps) if s["step"] == "cdk deploy" and s["status"] == "ok"), None)
            if d["stage"] != "prod" or i is None:
                continue
            end = prod_check.parse_ts(d["ts"]).timestamp()
            after = sum(s["seconds"] for s in steps[i + 1:] if not s.get("within"))
            rows.append((end - d["total_s"], end - after, d["commit"][:7]))
        except (ValueError, KeyError, TypeError):
            continue
    return sorted(rows)


def deploy_releases(rows: list, since: float, until: float, updates: list) -> list:
    """(time the code went live, sha) up to `until`: the deploys in the window and the one in force at its start.
    updates: (seconds, logical ID) of the stack's finished Lambda updates. The upload processing function's dates
    a deploy, else the last function's, else the end of the cdk deploy step."""
    live = []
    for started, ended, sha in rows:
        mine = [(t, logical) for t, logical in updates if started <= t <= ended + 5]
        process = [t for t, logical in mine if re.match(r"ProcessFunction[0-9A-F]{8}$", logical)]
        live.append((min(process) if process else max((t for t, _ in mine), default=ended), sha))
    before = [r for r in live if r[0] <= since]
    return before[-1:] + [r for r in live if since < r[0] <= until]


def function_updates(client, back_to: float) -> list:
    """The stack's finished Lambda updates since `back_to` (the events come newest first)."""
    out = []
    for page in client.get_paginator("describe_stack_events").paginate(StackName=STACK):
        for e in page["StackEvents"]:
            t = e["Timestamp"].timestamp()
            if t < back_to:
                return out
            if (e.get("ResourceType") == "AWS::Lambda::Function"
                    and e.get("ResourceStatus") in ("UPDATE_COMPLETE", "CREATE_COMPLETE")):
                out.append((t, e["LogicalResourceId"]))
    return out


def raw_listing(s3) -> dict:
    """{key: LastModified seconds} of every raw upload."""
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix="raw/")
    return {o["Key"]: o["LastModified"].timestamp() for page in pages for o in page.get("Contents", [])
            if STAMP.search(o["Key"])}


def file_copies(key: str, path: Path, at: float, starts: set) -> list:
    """[((steam, start), (at, route, data))] of the wanted runs in one raw file."""
    steam, route = key.split("/")[1], "mod" if key.endswith(".mod.ndjson.gz") else "site"
    out = []
    try:
        for line in handler.iter_upload_lines(path.read_bytes()):
            if not any(int(n) in starts for n in START.findall(line)):
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("start_time") in starts:
                out.append(((steam, d["start_time"]), (at, route, d)))
    except Exception:  # noqa: BLE001 -- a body that is not gzip'd lines holds no copy
        pass
    return out


def read_copies(paths: dict, times: dict, wanted: dict, mapper=map) -> dict:
    """{(steam, start): [(at, route, data)] oldest first} from every raw file of the players in `wanted`
    ({steam: start times})."""
    files = sorted((k for k in paths if k in times and k.split("/")[1] in wanted), key=lambda k: (times[k], k))
    copies = collections.defaultdict(list)
    if files:
        for found in mapper(file_copies, files, [paths[k] for k in files], [times[k] for k in files],
                            [wanted[k.split("/")[1]] for k in files]):
            for run_key, copy in found:
                copies[run_key].append(copy)
    return copies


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
    s3 = boto3.client("s3")
    cache = s3_cache.ObjectCache(BUCKET, "prod", s3=s3)
    cloudformation = boto3.client("cloudformation")

    def read_releases():
        if args.release:
            given = (r.split("=", 1) for r in args.release)
            return [(prod_check.parse_ts(a).timestamp(), sha) for a, sha in given], "--release"
        rows = cdk_deploys(main_checkout() / "local_data" / "deploy-timings.jsonl")
        older = [r for r in rows if r[1] <= lo]
        back_to = min([lo] + [r[0] for r in older[-1:]])
        source = "local_data/deploy-timings.jsonl, dated by the stack's processing function update"
        try:
            updates = function_updates(cloudformation, back_to)
        except Exception as e:  # noqa: BLE001 -- the report says which times it used
            updates = []
            source = f"local_data/deploy-timings.jsonl, end of cdk deploy (stack events not read: {type(e).__name__})"
        return deploy_releases(rows, lo, hi, updates), source

    def sync():
        out = {}
        for prefix in ("raw/", "telemetry/"):
            out[prefix] = cache.sync(prefix)
            print(cache.describe(), file=sys.stderr)
        return out

    def read_logs():
        names = [ctx.prod_group(g) for g in GROUPS]
        found = prod_check.side_by_side(lambda n: ctx.filter_events(n, PATTERN), names)
        return [(e["timestamp"] / 1000, g, e["message"], e.get("logStreamName"))
                for g, es in zip(GROUPS, found) for e in es]

    workers = ProcessPoolExecutor(min(WORKERS, os.cpu_count() or 1))
    with ThreadPoolExecutor(5) as pool:
        released = pool.submit(timed, "releases", read_releases)
        listed = pool.submit(timed, "raw listing", lambda: raw_listing(s3))
        synced = pool.submit(timed, "sync", sync)
        logged = pool.submit(timed, "logs", read_logs)
        health = pool.submit(timed, "metrics", lambda: prod_check.check_lambda(ctx))
        paths, events = synced.result(), logged.result()
        health, times = health.result(), listed.result()

    times = {k: t for k, t in times.items() if k in paths["raw/"]}
    uploads = timed("parse", lambda: [upload_of(k, paths["raw/"][k].read_bytes(), at)
                                      for k, at in sorted(times.items()) if lo <= at <= hi])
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
        slugs = sorted({slug for slug, _ in months})
        with ThreadPoolExecutor(8) as pool:
            docs = pool.map(lambda s: store.get(handler.blob_key(s)), slugs)
            profiles = {slug: {ts for m in (handler._unpack(got[0]).get("months") or {}).values() for ts in m}
                        if got else set() for slug, got in zip(slugs, docs)}
        return results, served, profiles

    results, served, profiles = timed("results, months and profiles", reads)
    stored, wanted = {}, collections.defaultdict(set)
    for up in uploads:
        for d in up["runs"]:
            wanted[up["steam"]].add(d.get("start_time"))
            path = paths["telemetry/"].get(handler.telemetry_key(up["steam"], d.get("start_time")))
            if path:
                try:
                    doc = handler._unpack(path.read_bytes())
                    if not isinstance(doc, dict):
                        raise ValueError("not an object")
                except Exception as e:  # noqa: BLE001
                    doc = {"unreadable": type(e).__name__}
                stored[(up["steam"], d.get("start_time"))] = doc
    copies = timed("raw copies", lambda: read_copies(paths["raw/"], times, wanted,
                                                    lambda *a: workers.map(*a, chunksize=8)))

    releases, source = released.result()
    lines, flags = timed("checks", lambda: audit(uploads, results, events, served, stored, releases,
                                                 profiles=profiles, copies=copies,
                                                 received={STAMP.search(k).group(2) for k in times},
                                                 mapper=workers.map))
    workers.shutdown()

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
