"""
Browser check for a player page whose month downloads (/users/<slug>/<YYYY-MM>.json.gz) stall. Local only: it
starts its own preview server and, in front of it, tools/stall_server.mjs (TLS HTTP/2, as production serves
them) once per scenario, and never touches a live site (the browser resolves no other host).

    python tools/check_month_stall.py                      # about a minute
    python tools/check_month_stall.py --only never
    python tools/check_month_stall.py --slow             # also the scenarios too long for a normal run
    python tools/check_month_stall.py --dist DIR --report  # measure an older build, no pass/fail

Needs dist/ (python build_site.py), node, and Playwright + cryptography (infra/.venv). The profiles are
local_data/users ($SMS_LOCAL_USERS), or the main checkout's in a worktree that has none.

Scenarios (the fault hits the profile's largest month):
  normal            nothing wrong
  stream-heals      attempt 1's stream stops at ~30% for good; attempt 2 is fine
  connection-heals  attempt 1's whole connection freezes for good; a new connection is fine
  all-months        the same, frozen while every month is still unfinished
  self-heal         the connection freezes for 13 s, then resumes
  never             every attempt stalls for good
  reset             attempt 1's stream is reset mid-body
  slow              400 kbit/s and 400 ms latency, nothing stalled
  revisit           stream-heals, then the page is reloaded in the same context
  changed-stall     three loads in one context: the month is kept, then it changes behind the same address and the
                    HEAD asking for its version gets no answer (the backup must show the new contents),
                    then a third load
  same-stall        the same with the month unchanged
  warm              a first load and a reload at 400 ms latency, timed (--only; no verdict beyond loading)
  slow-2g           150 kbit/s and 400 ms latency, nothing stalled (--slow or --only; about 2 min)

A request here is a GET download. For each month the page first sends a HEAD for the ETag, then a GET of the
address with ?v=<ETag>, which the browser answers from its kept copy when the file has not changed.

Fails (without --report): normal and slow must load with one HEAD and one request per month; stream-heals,
connection-heals, reset, all-months and revisit must load every run once; stream-heals, connection-heals, all-months,
self-heal and every load of revisit, changed-stall and same-stall must take at most 10 s; all-months must have frozen
every month; the last load of revisit, changed-stall and same-stall must send one HEAD per month, answered 200, and
download exactly the months whose ?v= address the browser does not hold: none, except in changed-stall the changed
month (the backup took its new contents from the plain address). revisit's second load must download exactly the
faulted month (its backup came from the plain address); changed-stall and same-stall must show the right contents on
all three loads and have stalled the HEAD on the second; self-heal and slow-2g must never show the error; slow-2g
must load every run once; never must show the error after the faulted month was asked for twice (the request and its
backup), both stalled. Exit 1 on any failure, 2 when it cannot run, 0 when clean.
"""
import argparse
import asyncio
import base64
import collections
import datetime
import gzip
import hashlib
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from preview_server import ROOT, local_slugs, start_server, stop_server   # noqa: E402

SERVER_JS = Path(__file__).resolve().parent / "stall_server.mjs"
DEFAULT_PROFILE = "antonii"      # about 750 KB of month files over 8 months
SIZE_RANGE = (600_000, 900_000)
ERROR_TEXT = "Something went wrong loading this profile"
CAP_S = 45
CAPS_S = {"slow": 90, "slow-2g": 240}
HEAL_MAX_MS = 10_000
SLOW_ONLY = ("slow-2g",)         # too long for a normal run
ONLY = ("warm",)                 # a measurement, run by name
TWO_MONTHS = ("changed-stall", "same-stall")   # another month's answer is what starts the backup in time
SIDE_BY_SIDE = 4

SCENARIOS = {
    "normal": {},
    "stream-heals": {"fault": "stream", "affected": 1},
    "connection-heals": {"fault": "connection", "affected": 1},
    "all-months": {"fault": "connection", "affected": 1, "month": "all"},
    "self-heal": {"fault": "connection", "affected": 1, "healMs": 13000},
    "never": {"fault": "stream", "affected": "all"},
    "reset": {"fault": "reset", "affected": 1},
    "slow": {"kbps": 400, "latencyMs": 400},
    "revisit": {"fault": "stream", "affected": 1, "visits": 3},
    "changed-stall": {"fault": "stream", "faultOn": "HEAD", "affected": 1, "faultAt": 2, "changeFrom": 2, "visits": 3},
    "same-stall": {"fault": "stream", "faultOn": "HEAD", "affected": 1, "faultAt": 2, "visits": 3},
    "warm": {"latencyMs": 400, "visits": 2},
    "slow-2g": {"kbps": 150, "latencyMs": 400},
}

# When the page first shows its data, or its error. `seenError` also catches an error shown and then replaced.
WATCH_JS = """
window.__done = null; window.__seenError = false;
setInterval(() => {
  const main = document.body && document.body.textContent || '';
  const error = main.includes(%s);
  if (error) window.__seenError = true;
  if (window.__done) return;
  const html = document.documentElement;
  if (error) window.__done = { kind: 'error', ms: Math.round(performance.now()) };
  else if (window.DATA && DATA.runsData && DATA.runsData.length && !html.classList.contains('profile-loading'))
    window.__done = { kind: 'data', ms: Math.round(performance.now()) };
}, 50);
""" % json.dumps(ERROR_TEXT)

RUNS_JS = """() => { const r = window.DATA && DATA.runsData || []; const ts = r.map(x => x.ts);
  return { runs: r.length, duplicates: ts.length - new Set(ts).size, error: window.__seenError,
    changed: r.filter(x => x.seed === 'MONTH_B').length }; }"""
PROTOCOL_JS = """() => [...new Set(performance.getEntriesByType('navigation')
  .concat(performance.getEntriesByType('resource').filter(e => /\\/\\d{4}-\\d{2}\\.json\\.gz/.test(e.name)))
  .map(e => e.nextHopProtocol).filter(Boolean))]"""


def users_dir():
    env = os.environ.get("SMS_LOCAL_USERS")
    if env:
        return Path(env)
    own = ROOT / "local_data" / "users"
    if (own / "_index.json.gz").is_file():
        return own
    r = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                       capture_output=True, text=True)
    return Path(r.stdout.strip()).parent / "local_data" / "users" if r.returncode == 0 and r.stdout.strip() else own


def read_profile(users, slug):
    """{slug, months: {month: (bytes, runs)}, bytes, runs} from the profile's own files."""
    doc = json.load(gzip.open(users / f"{slug}.json.gz"))
    months = {}
    for month in sorted(doc.get("months") or {}):
        path = users / slug / f"{month}.json.gz"
        if path.is_file():
            months[month] = (path.stat().st_size, len(json.load(gzip.open(path)).get("runs") or []))
    return {"slug": slug, "months": months, "bytes": sum(b for b, _ in months.values()),
            "runs": sum(n for _, n in months.values())}


def choose_profile(users, wanted):
    if wanted:
        return read_profile(users, wanted)
    slugs = local_slugs()
    for slug in [DEFAULT_PROFILE] + sorted(slugs):
        if slug not in slugs or not (users / f"{slug}.json.gz").is_file():
            continue
        sizes = [p.stat().st_size for p in (users / slug).glob("????-??.json.gz")]   # nothing unpacked yet
        if SIZE_RANGE[0] <= sum(sizes) <= SIZE_RANGE[1] and len(sizes) >= 3:
            return read_profile(users, slug)
    raise RuntimeError("no local profile of 600-900 KB in several months")


def make_certificate(folder):
    """A throwaway certificate for 127.0.0.1. Returns (cert file, key file, SPKI hash for Chromium)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(hours=1)).not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
            .sign(key, hashes.SHA256()))
    cert_file, key_file = folder / "cert.pem", folder / "key.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    spki = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return cert_file, key_file, base64.b64encode(hashlib.sha256(spki).digest()).decode()


def start_stall(options):
    proc = subprocess.Popen(["node", str(SERVER_JS), json.dumps(options)], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True)
    line = proc.stdout.readline()
    if not line:
        stop_stall(proc)
        raise RuntimeError("stall_server.mjs did not start")
    return proc, json.loads(line)["port"]


def stop_stall(proc):
    """Closing its stdin makes it log what is still open and exit."""
    try:
        proc.stdin.close()
        proc.wait(5)
    except (OSError, subprocess.TimeoutExpired):
        proc.kill()
        proc.wait(5)


async def wait_done(page, limit_s):
    end = time.monotonic() + limit_s
    while time.monotonic() < end:
        try:
            done = await page.evaluate("() => window.__done")
        except Exception:   # between documents
            done = None
        if done:
            return done
        await asyncio.sleep(0.1)
    return {"kind": "stuck", "ms": None}


async def run_scenario(browser, name, profile, common, work):
    fault_month = max(profile["months"], key=lambda m: profile["months"][m][0])
    log = work / f"{name}.jsonl"
    log.write_text("")
    options = {**common, "month": fault_month, "months": len(profile["months"]), **SCENARIOS[name], "log": str(log)}
    proc, port = start_stall(options)
    result = {"name": name}
    ctx = None
    try:
        ctx = await browser.new_context()
        await ctx.add_init_script(WATCH_JS)
        page = await ctx.new_page()
        asked = []
        month_re = re.compile(rf"/users/{re.escape(profile['slug'])}/(\d{{4}}-\d{{2}})\.json\.gz")
        page.on("request", lambda r: r.method == "GET" and (m := month_re.search(r.url)) and asked.append(m.group(1)))
        cap = CAPS_S.get(name, CAP_S)
        answered = []   # time.monotonic() when each month's response began
        page.on("response", lambda r: r.request.method == "GET" and month_re.search(r.url)
                and answered.append(time.monotonic()))
        url = f"https://127.0.0.1:{port}/u/{profile['slug']}"
        start = time.monotonic()
        visits, logged = [], 0
        for n in range(SCENARIOS[name].get("visits", 1)):
            before = len(asked)
            if n:
                await page.reload(wait_until="commit", timeout=cap * 1000)
            else:
                await page.goto(url, wait_until="commit", timeout=cap * 1000)
            done = await wait_done(page, cap)
            visit = {**done, **await page.evaluate(RUNS_JS),
                     "requests": dict(sorted(collections.Counter(asked[before:]).items()))}
            await asyncio.sleep(0.5)   # answered and aborted requests reach the server's log
            lines = [json.loads(x) for x in log.read_text().splitlines()]
            visit["answers"], visit["heads"] = {}, {}   # per month: what each GET and each HEAD got
            for x in sorted(lines[logged:], key=lambda x: x["ms"]):
                kind = "heads" if x["method"] == "HEAD" else "answers"
                visit[kind].setdefault(x["month"], []).append(x["outcome"])
            logged = len(lines)
            visits.append(visit)
        result.update(visits[-1])
        result["visits"] = visits
        result["first_month_byte_ms"] = round((answered[0] - start) * 1000) if answered else None
        result["protocol"] = await page.evaluate(PROTOCOL_JS)
        result["requests"] = dict(sorted(collections.Counter(asked).items()))
    finally:
        try:
            if ctx:
                await ctx.close()
            await asyncio.sleep(0.3)   # the closed connections reach the server's log
        finally:
            stop_stall(proc)
    lines = [json.loads(x) for x in log.read_text().splitlines()]
    result["server"] = dict(sorted(collections.Counter(x["month"] for x in lines if x["method"] == "GET").items()))
    result["heads"] = dict(sorted(collections.Counter(x["month"] for x in lines if x["method"] == "HEAD").items()))
    result["frozen"] = sorted({x["month"] for x in lines if x["outcome"].startswith("connection frozen")})
    result["connections"] = len({x["conn"] for x in lines})
    result["cookie"] = any(x["cookie"] for x in lines)
    result["fault_month_log"] = [f"{x['method']} #{x['attempt']} conn {x['conn']} @{x['ms']}ms {x['outcome']}"
                                 + (" (on frozen conn)" if x["onFrozen"] else "")
                                 for x in sorted(lines, key=lambda x: x["ms"]) if x["month"] == fault_month]
    return result


def judge_visits(result, profile):
    """The failures of a scenario with more than one load in one context."""
    name, visits, fails = result["name"], result["visits"], []
    fault = max(profile["months"], key=lambda m: profile["months"][m][0])
    for n, v in enumerate(visits, 1):
        if v["kind"] != "data" or v["error"] or v["runs"] != profile["runs"] or v["duplicates"]:
            fails.append(f"load {n}: {v['kind']}, {v['runs']} runs with {v['duplicates']} duplicates")
        if v["ms"] is None or v["ms"] > HEAL_MAX_MS:
            fails.append(f"load {n} took {v['ms']} ms, limit {HEAL_MAX_MS}")
        want = profile["months"][fault][1] if name == "changed-stall" and n > 1 else 0
        if v["changed"] != want:
            fails.append(f"load {n}: {v['changed']} runs from the changed month, expected {want}")
    if name in ("changed-stall", "same-stall"):
        if "no-headers (HEAD), client aborted" not in visits[1]["heads"].get(fault, []):
            fails.append(f"load 2's HEAD did not stall: {visits[1]['heads'].get(fault)}")
    last = visits[-1]
    wrong = {m: last["heads"].get(m) for m in profile["months"] if last["heads"].get(m) != ["200"]}
    if wrong:
        fails.append(f"load {len(visits)} should send one HEAD per month: {wrong}")

    def downloads(n, want):   # the months load n took from the server, each this many times
        got = {m: len(found) for m, found in visits[n - 1]["answers"].items()}
        if got != want:
            fails.append(f"load {n} should download {want or 'nothing'}, downloaded {got or 'nothing'}")
    if name == "revisit":
        downloads(2, {fault: 1})   # load 1's backup came from the plain address, so ?v= was never kept
        downloads(3, {})
    else:
        downloads(3, {fault: 1} if name == "changed-stall" else {})
    return fails


def judge(result, profile):
    """The failures of one scenario."""
    name, fails = result["name"], []
    months = set(profile["months"])
    most = {m: max(result["requests"].get(m, 0), result["server"].get(m, 0)) for m in months}

    def all_runs():
        if result["kind"] != "data":
            fails.append(f"did not load ({result['kind']})")
        elif result["runs"] != profile["runs"] or result["duplicates"]:
            fails.append(f"{result['runs']} runs with {result['duplicates']} duplicates, expected {profile['runs']}")

    def in_time(load):
        if load["ms"] is None or load["ms"] > HEAL_MAX_MS:
            fails.append(f"took {load['ms']} ms, limit {HEAL_MAX_MS}")

    if name in ("stream-heals", "connection-heals", "all-months", "self-heal"):
        in_time(result)
    if name == "all-months" and set(result["frozen"]) != months:
        fails.append(f"the freeze caught only {result['frozen']}")
    if "visits" in SCENARIOS[name]:
        if name != "warm":
            fails += judge_visits(result, profile)
        else:
            all_runs()
    if name in ("normal", "slow"):
        all_runs()
        wrong = {m: n for m, n in most.items() if n != 1}
        if wrong:
            fails.append(f"not one request per month: {wrong}")
        wrong = {m: result["heads"].get(m, 0) for m in months if result["heads"].get(m) != 1}
        if wrong:
            fails.append(f"not one HEAD per month: {wrong}")
    elif name in ("stream-heals", "connection-heals", "all-months", "reset"):
        all_runs()
    elif name in ("self-heal", "slow-2g"):
        if result["error"]:
            fails.append("showed the error")
        all_runs()
    elif name == "never":
        if result["kind"] != "error":
            fails.append(f"no error shown ({result['kind']})")
        fault = max(profile["months"], key=lambda m: profile["months"][m][0])
        asked, served = result["requests"].get(fault, 0), result["server"].get(fault, 0)
        downloads = [x for x in result["fault_month_log"] if x.startswith("GET")]
        if (asked, served) != (2, 2) or not all("stream stalled" in x for x in downloads):
            fails.append(f"the request and its backup should both have stalled: asked {asked}, "
                         f"served {result['fault_month_log']}")
        extra = {m: n for m, n in most.items() if m != fault and n != 1}
        if extra:
            fails.append(f"a healthy month was not asked for once: {extra}")
    return fails


def counts(per_month, months):
    values = [per_month.get(m, 0) for m in months]
    return "/".join(map(str, values)) if values else "-"


async def run_all(names, profile, common, work, spki):
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        # The pinned key makes the certificate count as good, so Chromium caches what it fetches (it does not
        # over a connection with an ignored certificate error). No host but this machine resolves.
        browser = await p.chromium.launch(args=[f"--ignore-certificate-errors-spki-list={spki}",
                                                "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
        gate = asyncio.Semaphore(SIDE_BY_SIDE)

        async def one(name):
            async with gate:
                return await run_scenario(browser, name, profile, common, work)
        try:
            # slow first: the longest one then runs beside the others, not after them
            order = sorted(names, key=lambda n: -CAPS_S.get(n, CAP_S))
            done = {r["name"]: r for r in await asyncio.gather(*map(one, order))}
            return [done[n] for n in names]
        finally:
            await browser.close()


def main():
    ap = argparse.ArgumentParser(description="Check the player page when month downloads stall (local only).")
    ap.add_argument("--dist", type=Path, help="serve this build's files instead of dist/")
    ap.add_argument("--profile", help=f"profile slug (default {DEFAULT_PROFILE}, else another of 600-900 KB)")
    ap.add_argument("--only", choices=list(SCENARIOS))
    ap.add_argument("--slow", action="store_true", help="also run " + ", ".join(SLOW_ONLY))
    ap.add_argument("--json", type=Path, help="write the results here")
    ap.add_argument("--report", action="store_true", help="measure only, no pass/fail")
    args = ap.parse_args()
    if args.dist and not (args.dist / "index.html").is_file():
        print(f"check_month_stall: no build in {args.dist}", file=sys.stderr)
        return 2
    if not (ROOT / "dist" / "index.html").is_file():
        print("check_month_stall: no dist/ here; run python build_site.py first", file=sys.stderr)
        return 2
    if not shutil.which("node"):
        print("check_month_stall: node is not on PATH", file=sys.stderr)
        return 2
    try:
        import cryptography   # noqa: F401
        import playwright     # noqa: F401
    except ImportError:
        print("check_month_stall: Playwright or cryptography is missing (use infra/.venv/Scripts/python)", file=sys.stderr)
        return 2

    skipped = 0
    started, proc, work = time.time(), None, Path(tempfile.mkdtemp(prefix="smst-stall-"))
    try:
        users = users_dir()
        os.environ["SMS_LOCAL_USERS"] = str(users)
        profile = choose_profile(users, args.profile)
        names = [args.only] if args.only else [n for n in SCENARIOS
                                              if n not in ONLY and (args.slow or n not in SLOW_ONLY)]
        cert, key, spki = make_certificate(work)
        if len(profile["months"]) < 2:
            print(f"check_month_stall: {' and '.join(TWO_MONTHS)} need a profile with at least two months; "
                  f"{profile['slug']} has {len(profile['months'])}, so they are not run", file=sys.stderr)
            skipped = sum(n in TWO_MONTHS for n in names)
            names = [n for n in names if n not in TWO_MONTHS]
            if not names:
                return 2
        proc, base = start_server()
        common = {"upstream": base, "cert": str(cert), "key": str(key),
                  "overlay": str(args.dist.resolve()) if args.dist else None}
        results = asyncio.run(run_all(names, profile, common, work, spki))
    except (Exception, SystemExit) as exc:   # no verdict: not a pass
        print(f"check_month_stall: could not finish ({type(exc).__name__}): {str(exc)[:400]}", file=sys.stderr)
        return 2
    finally:
        stop_server(proc)
        shutil.rmtree(work, ignore_errors=True)

    months = sorted(profile["months"])
    fault_month = max(months, key=lambda m: profile["months"][m][0])
    print(f"profile {profile['slug']}: {profile['bytes']} bytes, {profile['runs']} runs; month bytes "
          + ", ".join(f"{m} {profile['months'][m][0]}" for m in months) + f"; fault on {fault_month}")
    failed = 0
    for r in results:
        took = f"{r['ms']} ms" if r["ms"] is not None else "never"
        print(f"{r['name']:17} {r['kind']:5} {took:>9}  runs {r['runs']}/{profile['runs']} dup {r['duplicates']}  "
              f"asked {counts(r['requests'], months)}  server {counts(r['server'], months)}  "
              f"conns {r['connections']}  {','.join(r['protocol'])}")
        for n, v in enumerate(r["visits"] if len(r["visits"]) > 1 else [], 1):
            took = f"{v['ms']} ms" if v["ms"] is not None else "never"
            answers = collections.Counter(o for found in v["answers"].values() for o in found)
            print(f"    load {n}: {v['kind']} {took}, runs {v['runs']}, changed {v['changed']}, "
                  f"HEADs {sum(map(len, v['heads'].values()))}, asked {counts(v['requests'], months)}; GET answers "
                  + (", ".join(f"{k} x{c}" for k, c in sorted(answers.items())) or "none")
                  + f"; {fault_month}: GET {v['answers'].get(fault_month, [])}, HEAD {v['heads'].get(fault_month, [])}")
        if r["name"] in SLOW_ONLY:
            print(f"    {sum(r['server'].values())} month requests; first month byte at {r['first_month_byte_ms']} ms")
        for line in r["fault_month_log"]:
            print(f"    {fault_month} {line}")
        if not args.report:
            for why in judge(r, profile):
                failed += 1
                print(f"FAIL {r['name']}: {why}")
    if args.json:
        args.json.write_text(json.dumps({"profile": profile, "fault_month": fault_month, "results": results}, indent=1),
                             encoding="utf-8")
    print(f"check_month_stall: {'measured' if args.report else f'{failed} failed'}"
          f"{f', {skipped} scenarios skipped' if skipped else ''} ({time.time() - started:.0f} s)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
