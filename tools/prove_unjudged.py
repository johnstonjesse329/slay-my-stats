#!/usr/bin/env python3
"""Proves row by row, from prod's data, the reasons number_checks/conditions.py excepts.

    python tools/prove_unjudged.py

Read only on AWS (the daily data check's download and cache). Each row a rule leaves unjudged for one of those
reasons is checked again by reading the raw uploads and the stored logs here, not with conditions.py. A row that
does not fit is listed by profile and start time. No Steam ID is printed."""
import datetime as dt
import gzip
import itertools
import json
import os
import shutil
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_published as cp  # noqa: E402
import daily_data_check as ddc  # noqa: E402
import s3_cache  # noqa: E402
from cpu_affinity import avoid_cpu0  # noqa: E402
from number_checks import conditions as c  # noqa: E402

RULES = {rule for rule, _ in c.CONDITIONS}
SHOWN = 8


def uploads(folder: Path) -> dict:
    """{start_time: [every uploaded copy, its log still in it]} of one account."""
    out = {}
    for path in sorted(folder.glob("*.gz"), key=lambda p: p.name):
        with gzip.open(path, "rt", encoding="utf-8") as f:
            for line in f:
                try:
                    doc = json.loads(line)
                except ValueError:
                    continue
                if isinstance(doc, dict):
                    out.setdefault(doc.get("start_time"), []).append(doc)
    return out


def events(log) -> list:
    return log if isinstance(log, list) else []


def names_seat(log) -> bool:
    return any("sourceSlot" in (e.get("a") or {}) and e["a"]["sourceSlot"] is not None
               or (e.get("a") or {}).get("targetSlot") is not None for e in events(log) if isinstance(e, dict))


def near(player_id, account: str) -> bool:
    """Whether a run file's player id is this account, in whole numbers: some builds store the id as a double,
    which moves it by at most c.ROUNDING."""
    try:
        return abs(int(player_id) - int(account)) <= c.ROUNDING
    except (TypeError, ValueError):
        return False


def misfit(why: str, row, copies: list, account: str, key: str, stored: set, fetch) -> str | None:
    """What contradicts the recorded reason for one row, or None."""
    for d in copies:
        ids = [str(p.get("id")) for p in d.get("players") or []]
        if any(near(a, b) for a, b in itertools.combinations(ids, 2)):
            return "two players have ids within rounding of each other"
    logs = [events((d.get("telemetry") or {}).get("log")) for d in copies]
    if why in (c.NO_LOG, c.NO_EVENT_LOG):
        if any(logs):
            return "an upload of the run holds a log"
        return "a log is stored under telemetry/" if key in stored else None
    if why == c.NO_SEATS:
        if not any(logs):
            return "no upload holds a log"
        if key in stored:
            logs.append(events(fetch(key).get("log")))
        return "a log of the run names a seat" if any(map(names_seat, logs)) else None
    if not copies:
        return "no upload found"
    for d in copies:
        players = d.get("players") or []
        mine = [i for i, p in enumerate(players) if near(p.get("id"), account)]
        if len(players) < 2:
            return "a solo run"
        if len(mine) != 1:
            return "the run file does not name the uploader at one seat"
        if row.seat == mine[0]:
            return "the uploader's own row"
    return None


def main() -> int:
    avoid_cpu0()
    os.environ.setdefault("AWS_PROFILE", "sms-claude")
    ddc.cp = cp
    s3 = ddc.Counted(ddc.connect())
    cache_root = Path(os.environ.get("SMST_S3_CACHE") or s3_cache.DEFAULT_ROOT)
    scratch = cache_root / "prove-unjudged"
    shutil.rmtree(scratch, ignore_errors=True)
    data = scratch / "data"
    try:
        ddc.download(s3, cache_root, data, ddc.now())
        checked, _, found = cp.check(data, None, RULES, None, 0, None)
        broken = sorted(k[1:] for k in checked if isinstance(k, tuple) and k[0] in (cp.SKIPPED, cp.CRASHED))
        if broken:
            print(f"FAILED, rules not run: {broken}")
            return 1
        accounts = {slug: account for account, slug in cp.players(data) if account and slug}
        stored = {f"telemetry/{a}/{ts}.json.gz" for a, times in
                  json.loads((data / c.STORED_LOGS).read_text(encoding="utf-8")).items() for ts in times}

        def fetch(key):
            body = s3.get_object(Bucket=ddc.BUCKET, Key=key)["Body"].read()
            return json.loads(gzip.decompress(body))

        rows, bad, held, have = Counter(), {}, Counter(), {}
        for f in found:
            why = f["unjudged"]
            key = (f["rule"], str(why))
            if not why or key not in c.CONDITIONS:
                continue
            account = accounts[f["run"]]
            if account not in have:
                have = {account: uploads(data / "raw" / account)}  # one account at a time: memory
            rows[key] += 1
            held[key] += bool(f.get("proven"))
            said = misfit(str(why), why, have[account].get(f["ts"], []), account,
                          f"telemetry/{account}/{f['ts']}.json.gz", stored, fetch)
            if said:
                bad.setdefault((*key, said), []).append((f["run"], f["ts"]))
        for key, count in sorted(rows.items()):
            wrong = sum(len(v) for k, v in bad.items() if k[:2] == key)
            print(f"{key[0]}: {key[1]}: {count} rows, {count - wrong} proven, {wrong} do not fit, "
                  f"{held[key]} excepted by the check's condition")
        for (rule, why, said), where in sorted(bad.items()):
            print(f"DOES NOT FIT, {rule}: {why}: {said}: {len(where)} rows, e.g. "
                  + ", ".join(f"{slug}@{ts}" for slug, ts in where[:SHOWN]))
        return 1 if bad or not rows else 0
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
