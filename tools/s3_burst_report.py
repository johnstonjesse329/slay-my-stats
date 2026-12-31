"""tools/s3_burst_report.py -- What drove the S3 request cost on a day (read-only).

When the morning digest's Health section flags the Kill-switch budget row, or a day's S3 requests look high, this
answers "who asked for what". One command prints, in this order:

  1. Only with --cost-explorer ($0.01 a request): Cost Explorer for the chosen days (one GetCostAndUsage call): the S3 request usage types with cost and quantity.
     ACCOUNT-WIDE: Cost Explorer cannot split by bucket, and prod and gamma share the account. A day Cost Explorer has
     not filled yet reads "not billed yet", never 0.
  2. For each day, from the S3 server access logs of that site's data bucket: total requests, operations, not-found
     split (404 / 403 / other), top requesters (role or service name, no addresses), top key prefixes (per-player ids
     and slugs collapsed), the busiest 3 hours (UTC) and the estimated dollars per operation class. A day older than the
     logs' 14-day life, or with no log files, reads "no logs (expired or none delivered)", never zero traffic.
  3. A sampling note. A day is ~29,000 tiny log files; by default at most 1,500 are read: every file larger than 3x
     the day's median size in full, the rest a stratified sample by hour (random inside an hour, seeded by the day),
     each hour scaled by its listed bytes. Figures from a sample read "about N". --full reads everything. The
     estimated request cost of the run is printed first and --yes is required above $0.05. Each day's log GET and
     PUT/LIST totals are cross-checked against Cost Explorer's quantity: a loud WARNING when they differ by more than
     25% (the logs are best-effort and cover only the data bucket while Cost Explorer is account-wide, so logs below
     the bill is expected).
  4. "What stands out": Observed (facts) and Possible cause (an inference, labelled), suppressed when the sample is thin.

Day D is the files named D plus the first two hours of D+1 (S3 names a file by delivery time); each request is
assigned to a day by its own timestamp and counted once by request id. A request delivered later than that is missed.

Log files come through the local cache (tools/s3_cache.py: write-once files keyed by ETag), so a repeat run downloads
nothing new. No address, Steam ID or player name is printed.

    $env:AWS_PROFILE = 'sms-claude'
    infra\\.venv\\Scripts\\python.exe tools/s3_burst_report.py --site prod                       # yesterday
    infra\\.venv\\Scripts\\python.exe tools/s3_burst_report.py --site prod --day 2026-12-19 --day 2026-12-18
    infra\\.venv\\Scripts\\python.exe tools/s3_burst_report.py --site gamma --since-first --yes

Exit code 0 unless the logs cannot be read (2 when --yes is needed and missing).
"""
import argparse
import collections
import datetime
import math
import random
import re
import statistics
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(_REPO_ROOT / "tools")]
import s3_cache  # noqa: E402

# site -> (access-log bucket, key prefix of the data bucket's logs)
SITES = {
    "prod": ("slay-my-stats-access-logs", "s3-data/prod-data/"),
    "gamma": ("slay-my-stats-gamma-access-logs", "s3-data/gamma-data/"),
}
LOG_DAYS = 14                  # the log bucket expires s3-data/ after this many days
MAX_FILES = 1500               # files read per day unless --full
BIG_FILE_X = 3                 # a file this many times the median size is always read in full
THIN_MIN = 10                  # an hour sampled with fewer files than this is "thin"
MIN_FILES_FOR_CONCLUSIONS = 200
GATE_USD = 0.05                # above this estimated request cost, --yes is required
GET_USD_PER_1K = 0.0004
PUT_USD_PER_1K = 0.005
CE_TOLERANCE = 0.25
S3_SERVICE = "Amazon Simple Storage Service"
CACHE_WORKERS = 8              # parallel downloads into the local cache

_TOKEN = re.compile(r'\[[^\]]*\]|"(?:[^"\\]|\\.)*"|\S+')
_TIER = re.compile(r"Requests(?:-[A-Za-z0-9]+)*?-Tier(\d)")

CLASS_GET = "GET"
CLASS_PUT = "PUT/LIST/POST"
CLASS_FREE = "free/other"


# ---------------------------------------------------------------------------
# log lines
# ---------------------------------------------------------------------------

def parse_line(line: str):
    """One S3 server access log line: owner, bucket, [time], address, requester, request id, operation, key,
    "request uri", status, error code, ... (quoted fields hold spaces; fields may be appended by AWS later).
    Returns the fields used, or None for a line that does not carry them. The address is never kept."""
    fields = _TOKEN.findall(line)
    if len(fields) < 11 or not fields[2].startswith("["):
        return None
    try:
        when = datetime.datetime.strptime(fields[2].strip("[]"), "%d/%b/%Y:%H:%M:%S %z").astimezone(datetime.timezone.utc)
        status = int(fields[9]) if fields[9] != "-" else 0
    except ValueError:
        return None
    return {"when": when, "requester": fields[4], "id": fields[5], "op": fields[6], "key": fields[7],
            "status": status, "error": fields[10]}


def op_class(op: str) -> str:
    """The S3 request-pricing class of a logged operation."""
    if op == "REST.GET.BUCKET" or op.startswith(("REST.PUT.", "REST.POST.", "REST.COPY.", "REST.GET.VERSIONS",
                                                  "REST.GET.BUCKETVERSIONS")):
        return CLASS_PUT
    if op.startswith(("REST.GET.", "REST.HEAD.", "WEBSITE.GET.", "WEBSITE.HEAD.")):
        return CLASS_GET
    return CLASS_FREE   # deletes, lifecycle (S3.*), batch ...


def who(requester: str) -> str:
    """A role or service name from the requester field; unknown and anonymous stay their own lines."""
    if requester in ("-", ""):
        return "anonymous (no requester)"
    m = re.search(r":assumed-role/([^/]+)", requester)
    if m:
        return f"role {m.group(1)}"
    m = re.search(r":user/([^/\s]+(?:/[^/\s]+)*)$", requester)
    if m:
        return f"user {m.group(1).split('/')[-1]}"
    if requester.startswith("svc:"):
        return f"service {requester[4:]}"
    if requester.endswith(":root"):
        return "account root"
    if re.fullmatch(r"[0-9a-f]{40,}", requester):
        return "unknown (canonical user id)"
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9._-]*", requester):
        return f"service {requester}"
    return "unknown"


_PER_ID_TOP = {"users", "ids", "coop", "limits", "raw", "telemetry"}   # second segment is a player id/slug/seed
_ID_LIKE = re.compile(r"^(?:\d{6,}|[0-9a-f]{12,}|[0-9A-Za-z_-]{20,})$")


def key_prefix(key: str) -> str:
    """A key with per-player ids, slugs, months and times collapsed so one line stands for a kind of key."""
    if key in ("-", ""):
        return "(bucket-level request)"
    segs = key.split("/")
    top = segs[0]
    if "/" not in key:
        return re.sub(r"\d{4}-\d{2}-\d{2}", "<day>", top)
    if top in ("raw", "telemetry"):
        return f"{top}/<id>"
    out = [top]
    for i, seg in enumerate(segs[1:], start=1):
        last = i == len(segs) - 1
        if seg.startswith("_"):
            out.append(seg)
        elif top in _PER_ID_TOP and i == 1:
            if last:
                out.append("*")
                break
            out.append("*")
        elif re.match(r"^\d{4}-\d{2}(-\d{2})?(\.|$)", seg):
            out.append(re.sub(r"^\d{4}-\d{2}(-\d{2})?", "<date>", seg))
        elif _ID_LIKE.match(seg.split(".")[0]):
            out.append("*")
        else:
            out.append(seg)
        if len(out) >= 3 and not last:
            out.append("...")
            break
    return "/".join(out)


# ---------------------------------------------------------------------------
# listing and sampling
# ---------------------------------------------------------------------------

def _next_day(day: str) -> str:
    return (datetime.date.fromisoformat(day) + datetime.timedelta(days=1)).isoformat()


def day_prefixes(prefix: str, day: str) -> list[str]:
    """The log-key prefixes that can hold day's requests: the day's own files and the first two hours of the next."""
    nxt = _next_day(day)
    return [prefix + day, prefix + nxt + "-00", prefix + nxt + "-01"]


def list_files(s3, bucket: str, prefixes) -> tuple[list[tuple[str, int]], int]:
    """([(key, bytes)], list requests made) under the prefixes."""
    out, pages = [], 0
    for p in prefixes:
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=p):
            pages += 1
            out.extend((o["Key"], o["Size"]) for o in page.get("Contents", []))
    return sorted(set(out)), pages


def plan_sample(files, prefix: str, day: str, max_files: int, full: bool):
    """Which files to read and with what weight. Returns (picks, hours) where picks is {key: weight} and hours maps
    the delivery hour of the name -> {"found", "read", "bytes", "readBytes", "exact"}. Files over BIG_FILE_X times
    the median size are read in full (weight 1); the rest is a stratified sample by hour, random inside an hour
    with the day as seed, every hour weighted by its listed bytes over the bytes read."""
    hours: dict[str, dict] = {}
    by_hour: dict[str, list] = {}
    for key, size in files:
        h = key[len(prefix):len(prefix) + 13]
        by_hour.setdefault(h, []).append((key, size))
        hs = hours.setdefault(h, {"found": 0, "read": 0, "bytes": 0, "readBytes": 0, "exact": False})
        hs["found"] += 1
        hs["bytes"] += size
    picks: dict[str, float] = {}
    if full or len(files) <= max_files:
        for key, _ in files:
            picks[key] = 1.0
        for h, hs in hours.items():
            hs.update(read=hs["found"], readBytes=hs["bytes"], exact=True)
        return picks, hours
    median = statistics.median(size for _, size in files)
    over = sorted(((s, k) for k, s in files if s > BIG_FILE_X * median), reverse=True)
    # a skewed day can have thousands of files over the line: read the largest in full, up to two thirds of the
    # budget; the others stay in their hour's sample (weighted by bytes like any other)
    big = {k for _, k in over[:max(0, max_files * 2 // 3)]}
    rest_total = len(files) - len(big)
    budget = max(len(by_hour), max_files - len(big))
    rng = random.Random(day)
    for h in sorted(by_hour):
        rest = [(k, s) for k, s in by_hour[h] if k not in big]
        for k, s in by_hour[h]:
            if k in big:
                picks[k] = 1.0
                hours[h]["read"] += 1
                hours[h]["readBytes"] += s
        if not rest:
            continue
        n = min(len(rest), max(1, round(budget * len(rest) / max(1, rest_total))))
        chosen = rng.sample(rest, n)
        rest_bytes = sum(s for _, s in rest)
        chosen_bytes = sum(s for _, s in chosen)
        weight = rest_bytes / chosen_bytes if chosen_bytes else len(rest) / n
        for k, s in chosen:
            picks[k] = weight
            hours[h]["read"] += 1
            hours[h]["readBytes"] += s
        hours[h]["exact"] = n == len(rest)
    return picks, hours


class Tally:
    """Weighted request counts for one day."""

    def __init__(self):
        self.total = 0.0
        self.by_class = collections.Counter()
        self.ops = collections.Counter()
        self.status = collections.Counter()       # "404" / "403" / "other"
        self.requesters = collections.Counter()
        self.prefixes = collections.Counter()
        self.hours = collections.Counter()
        self.hour_requesters = collections.defaultdict(collections.Counter)
        self.nf_requesters = collections.Counter()
        self.nf_prefixes = collections.Counter()
        self.get_requesters = collections.Counter()
        self.seen: set[str] = set()
        self.duplicates = 0
        self.malformed = 0

    def add(self, rec: dict, weight: float):
        self.total += weight
        self.by_class[op_class(rec["op"])] += weight
        self.ops[rec["op"]] += weight
        who_ = who(rec["requester"])
        self.requesters[who_] += weight
        pre = key_prefix(rec["key"])
        self.prefixes[pre] += weight
        h = rec["when"].hour
        self.hours[h] += weight
        self.hour_requesters[h][who_] += weight
        if op_class(rec["op"]) == CLASS_GET:
            self.get_requesters[who_] += weight
        st = rec["status"]
        if st == 404:
            self.status["404"] += weight
        elif st == 403:
            self.status["403"] += weight
        elif st >= 400:
            self.status["other"] += weight
        if st in (404, 403):
            self.nf_requesters[who_] += weight
            self.nf_prefixes[pre] += weight


def read_day(cache, s3, bucket, prefix: str, day: str, max_files: int, full: bool, plan=None):
    """Read the day's chosen log files (through the cache) into a Tally. Returns (tally, info)."""
    files, pages = plan[0], plan[1]
    picks, hours = plan_sample(files, prefix, day, max_files, full)
    tally = Tally()
    # fetch only the chosen keys, one cache sync per listing prefix
    cache.stage_dir.mkdir(parents=True, exist_ok=True)   # the cache's key check resolves paths; make the folder exist first
    stats = collections.Counter()
    for p in day_prefixes(prefix, day):
        cache.sync(p, want=lambda k, wanted=picks: k in wanted)
        stats.update(cache.last_stats)
    for key, weight in picks.items():
        data = cache.read(key).decode("utf-8", "replace")
        for line in data.splitlines():
            if not line.strip():
                continue
            rec = parse_line(line)
            if rec is None:
                tally.malformed += 1
                continue
            if rec["when"].date().isoformat() != day:
                continue
            if rec["id"] in tally.seen:
                tally.duplicates += 1
                continue
            tally.seen.add(rec["id"])
            tally.add(rec, weight)
    thin = sorted(h for h, hs in hours.items() if not hs["exact"] and hs["read"] < THIN_MIN)
    info = {"found": len(files), "read": len(picks), "hours": hours, "thin": thin,
            "estimated": any(not hs["exact"] for hs in hours.values()),
            "big": sum(1 for k in picks if picks[k] == 1.0 and not hours[k[len(prefix):len(prefix) + 13]]["exact"]),
            "cache": dict(stats)}
    return tally, info


# ---------------------------------------------------------------------------
# Cost Explorer
# ---------------------------------------------------------------------------

def cost_explorer(ce, first: str, last: str) -> dict:
    """{"days": {day: {"types": {usage type: (usd, quantity)}, "estimated": bool}}, "error": text or None} for
    first..last (inclusive), S3 only, daily, grouped by usage type. A day absent from the answer, or with no
    groups, is simply missing from "days" (not billed yet)."""
    end = (datetime.date.fromisoformat(last) + datetime.timedelta(days=1)).isoformat()
    days: dict[str, dict] = {}
    token = None
    try:
        while True:
            args = {"TimePeriod": {"Start": first, "End": end}, "Granularity": "DAILY",
                    "Metrics": ["UnblendedCost", "UsageQuantity"],
                    "Filter": {"Dimensions": {"Key": "SERVICE", "Values": [S3_SERVICE]}},
                    "GroupBy": [{"Type": "DIMENSION", "Key": "USAGE_TYPE"}]}
            if token:
                args["NextPageToken"] = token
            resp = ce.get_cost_and_usage(**args)
            for r in resp.get("ResultsByTime", []):
                groups = r.get("Groups") or []
                if not groups:
                    continue
                d = days.setdefault(r["TimePeriod"]["Start"], {"types": {}, "estimated": False})
                d["estimated"] = d["estimated"] or bool(r.get("Estimated"))
                for g in groups:
                    m = g["Metrics"]
                    d["types"][g["Keys"][0]] = (float(m["UnblendedCost"]["Amount"]), float(m["UsageQuantity"]["Amount"]))
            token = resp.get("NextPageToken")
            if not token:
                break
    except Exception as e:  # noqa: BLE001
        code = ((getattr(e, "response", None) or {}).get("Error") or {}).get("Code", "")
        if "AccessDenied" in code or "Unauthorized" in code or "AccessDenied" in type(e).__name__:
            return {"days": {}, "error": "Cost Explorer was denied: the profile lacks ce:GetCostAndUsage "
                                         "(the log sections below still run)"}
        return {"days": {}, "error": f"Cost Explorer could not be read ({code or type(e).__name__}); "
                                     "the log sections below still run"}
    return {"days": days, "error": None}


def tier_totals(day_ce: dict) -> dict:
    """{"1": (usd, qty), "2": (usd, qty)} summed over every storage class's request usage types."""
    out = {"1": [0.0, 0.0], "2": [0.0, 0.0]}
    for ut, (usd, qty) in day_ce["types"].items():
        m = _TIER.search(ut)
        if m and m.group(1) in out:
            out[m.group(1)][0] += usd
            out[m.group(1)][1] += qty
    return {k: tuple(v) for k, v in out.items()}


# ---------------------------------------------------------------------------
# output
# ---------------------------------------------------------------------------

def n(x) -> str:
    return f"{round(x):,}"


def about(info, x) -> str:
    return ("about " if info["estimated"] else "") + n(x)


def pct(part, whole) -> str:
    return f"{100 * part / whole:.0f}%" if whole else "0%"


def top(counter, k=5, total=None):
    total = total if total is not None else sum(counter.values())
    return [(name, c, pct(c, total)) for name, c in counter.most_common(k)]


def render_ce(ce_result: dict | None, days: list[str], out) -> None:
    out("== 1. Cost Explorer (ACCOUNT-WIDE: prod and gamma share the account; it cannot split by bucket) ==")
    if ce_result is None:
        out("  Not asked: add --cost-explorer (it costs $0.01 a request).")
        return
    if ce_result["error"]:
        out(f"  {ce_result['error']}")
        return
    for day in days:
        d = ce_result["days"].get(day)
        if d is None:
            out(f"  {day}: not billed yet (Cost Explorer has not filled this day)")
            continue
        out(f"  {day}{' (estimated)' if d['estimated'] else ''}:")
        req = {ut: v for ut, v in d["types"].items() if "Request" in ut or "Tier" in ut}
        t = tier_totals(d)
        out(f"    Tier1 (PUT/COPY/POST/LIST): ${t['1'][0]:.4f}   {n(t['1'][1])} requests")
        out(f"    Tier2 (GET and others):     ${t['2'][0]:.4f}   {n(t['2'][1])} requests")
        for ut, (usd, qty) in sorted(req.items(), key=lambda kv: -kv[1][0])[:8]:
            out(f"      {ut}: ${usd:.4f}  {n(qty)}")


def render_day(day, tally, info, ce_day, out, site, asked=True) -> None:
    out(f"-- {day} ({site} data bucket) --")
    est = info["estimated"]
    out(f"  Total requests: {about(info, tally.total)}   (log files read {n(info['read'])} of {n(info['found'])} found"
        + (f"; {n(info['big'])} large ones read in full" if info["estimated"] else "") + ")")
    if info["thin"]:
        out(f"  Thin hours (under {THIN_MIN} files sampled, figures for them are rough): "
            + ", ".join(h[5:] for h in info["thin"]) + " (MM-DD-HH, by delivery)")
    if tally.duplicates or tally.malformed:
        out(f"  Skipped: {n(tally.duplicates)} duplicate request ids, {n(tally.malformed)} malformed lines")
    out("  By operation: " + ", ".join(f"{op} {n(c)}" for op, c in tally.ops.most_common(8)))
    nf = tally.status
    out(f"  Failed: 404 not found {n(nf['404'])}, 403 {n(nf['403'])}, other 4xx/5xx {n(nf['other'])}"
        f"   ({pct(nf['404'] + nf['403'], tally.total)} of requests are 404/403)")
    out("  Top requesters: " + "; ".join(f"{name} {n(c)} ({p})" for name, c, p in top(tally.requesters, 5, tally.total)))
    out("  Top key prefixes: " + "; ".join(f"{name} {n(c)} ({p})" for name, c, p in top(tally.prefixes, 6, tally.total)))
    busy = tally.hours.most_common(3)
    out("  Busiest hours (UTC): " + ", ".join(f"{h:02d}h {n(c)} ({pct(c, tally.total)})" for h, c in busy))
    gets, puts = tally.by_class[CLASS_GET], tally.by_class[CLASS_PUT]
    usd_g, usd_p = gets / 1000 * GET_USD_PER_1K, puts / 1000 * PUT_USD_PER_1K
    out(f"  Estimated request cost: GET {n(gets)} = ${usd_g:.4f}; PUT/LIST/POST {n(puts)} = ${usd_p:.4f}; "
        f"total ${usd_g + usd_p:.4f}" + (" (sampled, about)" if est else ""))
    out("  (data bucket only; the bill is account-wide. Logs below the bill is expected.)")
    if ce_day is not None:
        t = tier_totals(ce_day)
        for label, mine, theirs in (("GET vs Tier2", gets, t["2"][1]), ("PUT/LIST/POST vs Tier1", puts, t["1"][1])):
            if theirs and abs(mine - theirs) / theirs > CE_TOLERANCE:
                out(f"  WARNING: {label}: logs say {n(mine)}, Cost Explorer says {n(theirs)} "
                    f"({100 * (mine - theirs) / theirs:+.0f}%). Differs by more than {CE_TOLERANCE:.0%}: logs are best-effort "
                    f"and cover only the data bucket, so lower than the bill is expected; much higher is not.")
            elif theirs:
                out(f"  Cross-check {label}: logs {n(mine)}, Cost Explorer {n(theirs)} (within {CE_TOLERANCE:.0%})")
    elif not asked:
        out("  Cross-check: Cost Explorer was not asked, so the log totals are not checked.")
    else:
        out("  Cross-check: Cost Explorer has no figures for this day, so the log totals are not checked.")
    stands_out(tally, info, out)


def stands_out(tally: Tally, info: dict, out) -> None:
    out("  What stands out:")
    total = tally.total
    if not total:
        out("    Observed: no requests dated this day in the files read.")
        return
    observed, causes = [], []
    thin_sample = info["read"] < MIN_FILES_FOR_CONCLUSIONS and info["estimated"]
    busy_hour, busy_n = tally.hours.most_common(1)[0]
    if busy_n / total >= 0.25:
        observed.append(f"{pct(busy_n, total)} of the day's requests fell in hour {busy_hour:02d} UTC")
    hour_top = tally.hour_requesters[busy_hour].most_common(1)
    if hour_top and busy_n / total >= 0.25 and hour_top[0][1] / busy_n >= 0.5:
        observed.append(f"{pct(hour_top[0][1], busy_n)} of hour {busy_hour:02d} UTC came from {hour_top[0][0]}")
    elif tally.requesters:
        name, c = tally.requesters.most_common(1)[0]
        if c / total >= 0.5:
            observed.append(f"{pct(c, total)} of requests came from {name}")
    lost = tally.status["404"] + tally.status["403"]
    if lost / total >= 0.2 and lost >= 500:
        observed.append(f"{pct(lost, total)} of requests were 404/403 ({n(lost)})")
        if tally.nf_requesters and tally.nf_prefixes:
            r, rc = tally.nf_requesters.most_common(1)[0]
            p, pc = tally.nf_prefixes.most_common(1)[0]
            observed.append(f"{pct(rc, lost)} of those from {r}; {pct(pc, lost)} under {p}")
            causes.append(f"a reader looking up {p} keys that were never written (for example a rebuild or scan "
                          f"reading logs or objects that do not exist), run by {r}")
    gets = tally.by_class[CLASS_GET]
    if gets and tally.get_requesters:
        r, c = tally.get_requesters.most_common(1)[0]
        if c / gets >= 0.8 and lost / total < 0.2:
            observed.append(f"{pct(c, gets)} of GETs came from {r}")
    for o in observed:
        out(f"    Observed: {o}")
    if not observed:
        out("    Observed: nothing dominant (no single hour, requester or failure share stands out).")
    if thin_sample:
        out(f"    Possible cause: not drawn, the sample is too thin ({n(info['read'])} of {n(info['found'])} files read; "
            f"use --full).")
    elif causes:
        for c in causes:
            out(f"    Possible cause (inference, not verified): {c}")
    else:
        out("    Possible cause: none inferred.")


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def chosen_days(args, today: datetime.date) -> list[str]:
    if args.day:
        return sorted(set(args.day))
    yesterday = today - datetime.timedelta(days=1)
    if args.since_first:
        first = today.replace(day=1)
        if first > yesterday:
            first = yesterday
        return [(first + datetime.timedelta(days=i)).isoformat() for i in range((yesterday - first).days + 1)]
    return [yesterday.isoformat()]


def valid_day(text: str) -> str:
    try:
        return datetime.date.fromisoformat(text).isoformat()
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a YYYY-MM-DD day") from None


def estimate_usd(plans: dict, max_files: int, full: bool) -> float:
    """Upper bound of the run's own request cost: a GET per file to read (cached files cost nothing) plus the
    listings (each day is listed once here and once by the cache's sync per prefix)."""
    gets = 0
    lists = 0
    for files, pages in plans.values():
        lists += pages * 2
        gets += len(files) if full else min(len(files), max_files)
    return gets / 1000 * GET_USD_PER_1K + lists / 1000 * PUT_USD_PER_1K


def run(args, s3, ce, cache_root, today: datetime.date, out=print) -> int:
    bucket, prefix = SITES[args.site]
    days = chosen_days(args, today)
    cache = s3_cache.ObjectCache(bucket, f"{args.site}-access-logs", prefixes=(prefix,), root=cache_root, s3=s3,
                                workers=CACHE_WORKERS)
    plans = {}
    for day in days:
        age = (today - datetime.date.fromisoformat(day)).days
        if age > LOG_DAYS or age < 0:
            continue
        files, pages = list_files(s3, bucket, day_prefixes(prefix, day))
        plans[day] = (files, pages)
    cost = estimate_usd(plans, args.max_files, args.full)
    out(f"S3 burst report: {args.site} data bucket, days {days[0]}..{days[-1]} ({len(days)})")
    out(f"This run's own request cost: about ${cost:.4f} "
        f"({'every file' if args.full else f'at most {n(args.max_files)} files per day'}; files already in the local cache are not fetched again)")
    if cost > GATE_USD and not args.yes:
        out(f"Above ${GATE_USD:.2f}: not reading. Run again with --yes to go ahead.")
        return 2
    out("")
    ce_result = cost_explorer(ce, days[0], days[-1]) if args.cost_explorer else None
    render_ce(ce_result, days, out)
    out("")
    out(f"== 2. S3 server access logs, {args.site} data bucket ({bucket}/{prefix}) ==")
    for day in days:
        plan = plans.get(day)
        if plan is None or not plan[0]:
            out(f"-- {day} -- no logs (expired or none delivered)")
            out("")
            continue
        tally, info = read_day(cache, s3, bucket, prefix, day, args.max_files, args.full, plan=plan)
        render_day(day, tally, info, ce_result and ce_result["days"].get(day), out, args.site, asked=args.cost_explorer)
        c = info["cache"]
        out(f"  Local cache: listed {n(c.get('listed', 0))}, reused {n(c.get('reused', 0))}, "
            f"downloaded {n(c.get('downloaded', 0))} log files")
        out("")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(allow_abbrev=False, description="What drove the S3 request cost on a day (read-only).")
    ap.add_argument("--site", required=True, choices=sorted(SITES))
    ap.add_argument("--day", action="append", type=valid_day, metavar="YYYY-MM-DD", help="a day to report; repeatable (default: yesterday)")
    ap.add_argument("--since-first", action="store_true", help="every day from the 1st of this month through yesterday")
    ap.add_argument("--full", action="store_true", help="read every log file (no sampling)")
    ap.add_argument("--yes", action="store_true", help="go ahead when this run's estimated request cost is above $0.05")
    ap.add_argument("--cost-explorer", action="store_true",
                    help="also ask Cost Explorer for the days' S3 requests; it costs $0.01 a request")
    ap.add_argument("--max-files", type=int, default=MAX_FILES, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.day and args.since_first:
        ap.error("use --day or --since-first, not both")
    import boto3
    ce = boto3.client("ce", region_name="us-east-1") if args.cost_explorer else None
    return run(args, boto3.client("s3"), ce, None, datetime.datetime.now(datetime.timezone.utc).date())


if __name__ == "__main__":
    sys.exit(main())
