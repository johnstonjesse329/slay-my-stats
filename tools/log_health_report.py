"""tools/log_health_report.py -- How healthy the mod's event logs are, from the raw uploads (read-only).

Every upload from mod v0.0.19 carries `slay_my_stats_mod.logHealth` (hook failures, fights left open, ...).
This reads the recent mod uploads under raw/ in a stage's data bucket (through the local cache, tools/s3_cache.py:
one listing, and only uploads not seen before are downloaded; the cache's one-line count goes to stderr) and prints, by mod version: how many
runs sent logHealth, which hooks failed (runs, total failures, one sample message), recorder failures,
incomplete fights, ignored-event totals, truncated logs, and the runs whose log was cut off, as the ingest
decides it (the same code: handler._measured_rows -> measured.withheld_fights). Old mods send no logHealth;
their cut-off logs are still found from the log itself.

    $env:AWS_PROFILE = 'sms-claude'
    infra\\.venv\\Scripts\\python.exe tools/log_health_report.py --site prod --days 14
    infra\\.venv\\Scripts\\python.exe tools/log_health_report.py --site gamma --days 30 --json --show-runs

No Steam ID or player name is ever printed (counts only); --show-runs adds each affected run's start time.
Exit code 0 unless AWS cannot be read. The last line is `SUMMARY: ...`.
"""
import argparse
import concurrent.futures
import datetime
import gzip
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(_REPO_ROOT), str(_REPO_ROOT / "infra" / "lambda" / "ingest"), str(_REPO_ROOT / "tools"),
                str(_REPO_ROOT / "tools" / "power_curve")]
import handler  # noqa: E402
import measured  # noqa: E402
import derive_telemetry as dt  # noqa: E402
import s3_cache  # noqa: E402
import run  # noqa: E402
from deploy import DATA_BUCKETS  # noqa: E402

RAW_PREFIX = "raw/"
MOD_SUFFIX = ".mod.ndjson.gz"
FIRST_HEALTH_VERSION = (0, 0, 19)
_STAMP = re.compile(r"/(\d{8}T\d{6}Z)-[^/]*$")


def version_key(version: str) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", version if isinstance(version, str) else ""))


def explain_cut(cleaned: dict, parsed: dict) -> dict:
    """Debug facts about a run's open fights, no ids: counts of fight0/fight1/restart in the raw log, and for each
    fight of the public log that does not end in fight1: its index, whether a later fight0 or a restart follows it in
    the raw log, the timeline combats after its aligned floor (None when it has no node), and the last event kind."""
    raw = sorted(cleaned["log"], key=lambda e: e.get("q", 0))
    kinds = Counter(e.get("k") for e in raw)
    projected = dt.public_log(cleaned)
    public = projected["log"]
    fights = list(measured.party_fights(public))
    derived = dt.derive(projected, {}, junk=frozenset())
    eligible = dt.eligible_fights(derived["fights"])
    aligned = {id(f): n for f, n in measured.align(eligible, parsed.get("timeline") or [])}
    combats = [n["floor"] for n in parsed.get("timeline") or []
               if n.get("turns") or str(n.get("enc") or "").startswith("ENCOUNTER.")]
    last_node = [n for n in parsed.get("timeline") or [] if n.get("turns") or str(n.get("enc") or "").startswith("ENCOUNTER.")][-1:]
    final_enc = (last_node[0].get("fight") or last_node[0].get("enc")) if last_node else None
    open_fights = []
    for i, (fight, events) in enumerate(zip(derived["fights"], fights)):
        if events[-1].get("k") == "fight1":
            continue
        q = events[0].get("q")
        node = aligned.get(id(fight))
        open_fights.append({
            "index": i, "publicFights": len(fights), "laterFight0": any(e.get("k") == "fight0" and e["q"] > q for e in raw),
            "restartAfter": any(e.get("k") == "restart" and e["q"] > q for e in raw),
            "combatsAfter": None if node is None else sum(1 for f in combats if f > node["floor"]),
            "lastKind": events[-1].get("k"),
            "sameEncAsFinalCombat": fight.get("enc") == final_enc, "unmatchedFights": len(eligible) - len(aligned)})
    return {"mp": bool(parsed.get("mp")), "fight0": kinds["fight0"], "fight1": kinds["fight1"],
            "restart": kinds["restart"], "combats": len(combats), "lastEventKind": raw[-1].get("k"),
            "open": open_fights}


def analyse_run(data: dict, steam_id: str, cutoff: int = 0, explain: bool = False) -> dict | None:
    """One run line as the numbers the report adds up, or None for a run that is not a mod run or started before
    `cutoff`. Holds no Steam ID. `cut` is the reason the ingest would withhold a fight ("open", "err" or
    "incomplete"), or None."""
    mod = data.get("slay_my_stats_mod")
    start = data.get("start_time")
    if not isinstance(mod, dict) or type(start) is not int or start < cutoff:
        return None
    version = mod.get("version") if isinstance(mod.get("version"), str) else "?"
    health = run._log_health(data)
    cut = why = None
    cleaned = handler.clean_telemetry(data.get("telemetry"))
    if cleaned and cleaned.get("v") == 3:
        events = cleaned["log"]
        kinds = Counter(e.get("k") for e in events)
        # A speed gate only: a log with no err event, no incomplete fight and as many fight1 as fight0 cannot
        # have a fight withheld, so the (slow) parse is skipped. The verdict itself is the ingest's.
        if (kinds["err"] or (health or {}).get("incompleteFights") or kinds["fight1"] < kinds["fight0"]):
            try:
                parsed = run.parse_run_data(data, steam_id=steam_id)
                found = {}
                handler._measured_rows(cleaned, parsed, strict=True, cut=found)
                cut = found.get("reason")
                if explain and cut:
                    why = explain_cut(cleaned, parsed)
            except Exception:  # noqa: BLE001 -- an unreadable run is counted, not fatal
                cut = "unreadable"
    return {"start": start, "version": version, "health": health, "cut": cut, **({"why": why} if why else {})}


def aggregate(runs: list[dict]) -> dict:
    """The report's numbers from analyse_run() results."""
    by = defaultdict(lambda: {
        "runs": 0, "withHealth": 0, "hookFailureRuns": 0, "hooks": {}, "recorderFatalRuns": 0,
        "incompleteRuns": 0, "ignored": Counter(), "truncatedRuns": 0, "cutRuns": 0, "cutReasons": Counter(),
        "starts": defaultdict(list)})
    for r in runs:
        v = by[r["version"]]
        v["runs"] += 1
        health = r["health"]
        if health:
            v["withHealth"] += 1
            failures = health.get("hookFailures") or {}
            if failures:
                v["hookFailureRuns"] += 1
                v["starts"]["hookFailures"].append(r["start"])
            for hook, f in failures.items():
                h = v["hooks"].setdefault(hook, {"runs": 0, "n": 0, "sample": None})
                h["runs"] += 1
                h["n"] += f.get("n", 0)
                h["sample"] = h["sample"] or f.get("first")
            if health.get("recorderFatal"):
                v["recorderFatalRuns"] += 1
                v["starts"]["recorderFatal"].append(r["start"])
            if health.get("incompleteFights"):
                v["incompleteRuns"] += 1
                v["starts"]["incompleteFights"].append(r["start"])
            v["ignored"].update(health.get("ignoredPreview") or {})
            if health.get("truncated"):
                v["truncatedRuns"] += 1
                v["starts"]["truncated"].append(r["start"])
        if r["cut"]:
            v["cutRuns"] += 1
            v["cutReasons"][r["cut"]] += 1
            v["starts"]["cutOff"].append(r["start"])
    versions = {}
    for name in sorted(by, key=version_key):
        v = by[name]
        versions[name] = {**v, "ignored": dict(v["ignored"]), "cutReasons": dict(v["cutReasons"]),
                          "starts": {k: sorted(s) for k, s in v["starts"].items()}}
    return {"runs": len(runs), "versions": versions}


def summary_line(report: dict) -> str:
    versions = report["versions"]
    new = sum(v["runs"] for n, v in versions.items() if version_key(n) >= FIRST_HEALTH_VERSION)
    failing = sum(v["hookFailureRuns"] for v in versions.values())
    cut = sum(v["cutRuns"] for v in versions.values())
    cut_new = sum(v["cutRuns"] for n, v in versions.items() if version_key(n) >= FIRST_HEALTH_VERSION)
    where = "none" if not cut else ("all < v0.0.19" if not cut_new else f"{cut_new} at v0.0.19+")
    return (f"SUMMARY: {report['runs']} runs, v0.0.19+: {new}, hook failures: {failing} runs, "
            f"cut-off logs: {cut} runs ({where})")


def _when(ts: int) -> str:
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M")


def render(report: dict, show_runs: bool = False) -> str:
    out = []
    for name, v in report["versions"].items():
        out.append(f"mod {name}: {v['runs']} runs, {v['withHealth']} with logHealth")
        if not v["withHealth"] and not v["cutRuns"]:
            continue
        out.append(f"  runs with hook failures: {v['hookFailureRuns']}")
        for hook, h in sorted(v["hooks"].items(), key=lambda kv: -kv[1]["n"]):
            out.append(f"    {hook}: {h['runs']} runs, {h['n']} failures, e.g. {h['sample'] or '-'}")
        out.append(f"  recorderFatal: {v['recorderFatalRuns']} runs, incomplete fights: {v['incompleteRuns']} runs, "
                   f"truncated: {v['truncatedRuns']} runs")
        if v["ignored"]:
            out.append("  ignored events: " + ", ".join(f"{k} {n}" for k, n in sorted(v["ignored"].items())))
        reasons = ", ".join(f"{k} {n}" for k, n in sorted(v["cutReasons"].items()))
        out.append(f"  log cut off: {v['cutRuns']} runs" + (f" ({reasons})" if reasons else ""))
        if show_runs:
            for what, starts in v["starts"].items():
                out.append(f"  {what} run starts: " + ", ".join(_when(s) for s in starts))
    out.append(summary_line(report))
    return "\n".join(out)


def wanted_upload(since: datetime.datetime):
    """The cache's `want` predicate: a mod upload under raw/ stamped at or after `since`."""
    def want(key: str) -> bool:
        stamp = _STAMP.search(key)
        if not key.endswith(MOD_SUFFIX) or not stamp:
            return False
        when = datetime.datetime.strptime(stamp.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=datetime.timezone.utc)
        return when >= since
    return want


def read_upload(cache, key: str, steam_id: str, cutoff: int, explain: bool = False) -> list[dict]:
    body = cache.read(key)
    out = []
    for line in handler.iter_upload_lines(body):
        try:
            data = json.loads(line, parse_constant=lambda c: None)
            found = analyse_run(data, steam_id, cutoff, explain) if isinstance(data, dict) else None
        except (ValueError, TypeError, RecursionError):
            continue
        if found:
            out.append(found)
    return out


def make_cache(s3, bucket: str, stage: str, root=None) -> s3_cache.ObjectCache:
    return s3_cache.ObjectCache(bucket, stage, root=root, s3=s3)


def collect(cache, days: float, now: datetime.datetime | None = None, workers: int = 16,
            explain: bool = False) -> list[dict]:
    """The recent mod runs, read through the local cache (`cache`: an s3_cache.ObjectCache for the stage's
    bucket), so only uploads not seen before are downloaded."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    cutoff = now - datetime.timedelta(days=days)
    uploads = [(key, key.split("/")[1]) for key in cache.sync(RAW_PREFIX, want=wanted_upload(cutoff))]
    runs = []
    seen = set()
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for rows in pool.map(lambda u: read_upload(cache, u[0], u[1], int(cutoff.timestamp()), explain), uploads):
            for r in rows:  # a run lives in every upload that carried it: count it once
                ident = (r["start"], r["version"])
                if ident not in seen:
                    seen.add(ident)
                    runs.append(r)
    return runs


def main(argv=None, cache_root=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--site", choices=sorted(DATA_BUCKETS), required=True)
    ap.add_argument("--days", type=float, required=True, help="runs started in the last N days")
    ap.add_argument("--json", action="store_true", help="print the numbers as JSON (then the SUMMARY line)")
    ap.add_argument("--explain", action="store_true", help="debug: per cut-off run, the facts behind the verdict (no ids)")
    ap.add_argument("--show-runs", action="store_true", help="also list each affected run's start time (UTC)")
    args = ap.parse_args(argv)
    try:
        import boto3
        cache = make_cache(boto3.client("s3"), DATA_BUCKETS[args.site], args.site, root=cache_root)
        runs = collect(cache, args.days, explain=args.explain)
        print(cache.describe(), file=sys.stderr)
    except Exception as e:  # noqa: BLE001 -- AWS (credentials, permissions, network) is the one failure that is not 0
        print(f"AWS failed: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    if args.explain:
        for r in runs:
            if r.get("why"):
                print(json.dumps({"version": r["version"], "cut": r["cut"], **r["why"]}, sort_keys=True))
    report = aggregate(runs)
    if args.json:
        if not args.show_runs:
            for v in report["versions"].values():
                v.pop("starts")
        print(json.dumps(report, indent=1, sort_keys=True))
        print(summary_line(report))
    else:
        print(render(report, args.show_runs))
    return 0


if __name__ == "__main__":
    sys.exit(main())
