"""Whether a real mod upload and a real website upload have completed since the live release.

The one definition of that proof, shared by the morning digest (handler.py) and the PC watcher
(tools/upload_watch.py), and the one place its wording lives. No AWS or network code: the caller hands in a
store (get, list_modified) and how to unpack an object.

An upload is a stored result (users/_uploads/<id>) joined to the note kept when its upload URL was handed out
(analytics/<YYYY-MM>/<id>, handler.record_upload). It counts for a route only if the note says the URL was handed
out at or after the deploy. One with no usable note is "route unknown" and is never credited to a route.

A route is proven by a "done" result with runs added, already there, or held for content the game data lacks
(the upload was read and stored). It failed on a "failed" result. A later success never erases that.

A "done" result with nothing accepted and something rejected is routine (data from other mods, refused by rule),
so it is only counted and shown. A route that has no proven upload and NOTHING_FAILS of them has failed.
"""
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

KEEP_S = 7 * 24 * 3600   # upload results expire after this (the data bucket's users/_uploads/ rule)
RESULTS = "users/_uploads/"
ROUTES = (("mod", "mod"), ("site", "website"))   # the note's "via" -> the word in the line
NOTHING_ACCEPTED = "nothing accepted"
NOTHING_FAILS = 3
WORKERS = 8


def parse_deployed(text: str) -> float:
    """build.json's "deployed" (UTC, as deploy.build_stamp writes it) as a timestamp."""
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def since(deployed: float, now: float) -> float:
    """The earliest result worth reading."""
    return max(deployed, now - KEEP_S)


def _note(store, upload_id: str, modified: float, unpack) -> dict | None:
    """The note is written when the URL is handed out, before the result, so it may sit in the month before."""
    for t in (modified, modified - 24 * 3600):
        month = datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m")
        got = store.get(f"analytics/{month}/{upload_id}.json.gz")
        if got:
            return unpack(got[0])
    return None


def collect(store, start: float, unpack, seen: dict | None = None, deadline_s: float | None = None) -> list[tuple]:
    """(upload id, result's modified time, result, note or None) of each result modified from `start` on,
    read WORKERS at a time. `seen` ({upload id: modified}) leaves out the ones already read. A read that fails
    raises: a result that can't be read could be a failure. Past `deadline_s` seconds it raises TimeoutError."""
    end = None if deadline_s is None else time.monotonic() + deadline_s

    def left():
        return None if end is None else max(0.0, end - time.monotonic())

    def read(key, upload_id, modified):
        got = store.get(key)
        if got is None:   # expired since the listing
            return None
        return upload_id, modified, unpack(got[0]), _note(store, upload_id, modified, unpack)

    pool = ThreadPoolExecutor(max_workers=WORKERS)
    try:
        jobs = []
        for key, modified in pool.submit(store.list_modified, RESULTS).result(left()):
            upload_id = key.rsplit("/", 1)[-1].split(".", 1)[0]
            if modified >= start and (seen or {}).get(upload_id) != modified:
                jobs.append(pool.submit(read, key, upload_id, modified))
        return [got for job in jobs if (got := job.result(left())) is not None]
    finally:
        pool.shutdown(wait=False, cancel_futures=True)   # never wait on a read that hangs


def classify(result: dict) -> tuple[str, str | None] | None:
    """("proven", None), ("failed", code), ("nothing", None) for nothing accepted, or None."""
    status = result.get("status")
    if status == "failed":
        return "failed", str(result.get("error") or "unknown")
    if status != "done":
        return None
    if result.get("added", 0) + result.get("duplicates", 0) + result.get("held", 0) > 0:
        return "proven", None
    return ("nothing", None) if result.get("rejected", 0) > 0 else None


def _route(note: dict | None):
    """(via, handed out at) of a usable note, else None."""
    via, at = (note or {}).get("via"), (note or {}).get("at")
    return (via, at) if via in dict(ROUTES) and isinstance(at, (int, float)) else None


def settled(items) -> dict:
    """The `seen` entries of the items that need no second read: a final result with its route note."""
    return {upload_id: modified for upload_id, modified, result, note in items
            if result.get("status") in ("done", "failed") and _route(note)}


def new_proof() -> dict:
    """What has been seen so far (JSON-able). "nothing": {upload id: True}; "unknown": {upload id: code or None}."""
    return {**{via: {"first": None, "failed": {}, "nothing": {}} for via, _ in ROUTES}, "unknown": {}}


def add(proof: dict, deployed: float, items) -> dict:
    """Merge collect()'s items into `proof`. No failure already seen is taken away."""
    for upload_id, modified, result, note in items:
        verdict = classify(result)
        if verdict is None:
            continue
        kind, code = verdict
        routed = _route(note)
        if not routed:
            if modified >= deployed:
                proof["unknown"][upload_id] = code
            continue
        via, at = routed
        proof["unknown"].pop(upload_id, None)   # its note has turned up
        if at < deployed:
            continue
        route = proof[via]
        if kind == "failed":
            route["failed"][upload_id] = code
        elif kind == "nothing":
            route["nothing"][upload_id] = True
        else:
            route["nothing"].pop(upload_id, None)
            route["first"] = modified if route["first"] is None else min(route["first"], modified)
    return proof


def merge(proof: dict, other: dict) -> dict:
    """Add what an earlier watch of the same release saw."""
    for via, _ in ROUTES:
        mine, theirs = proof[via], other[via]
        firsts = [t for t in (mine["first"], theirs["first"]) if t is not None]
        mine["first"] = min(firsts) if firsts else None
        mine["failed"].update(theirs["failed"])
        mine["nothing"].update(theirs["nothing"])
    proof["unknown"] = {**other["unknown"], **proof["unknown"]}
    return proof


def all_proven(proof: dict) -> bool:
    return all(proof[via]["first"] is not None for via, _ in ROUTES)


def _codes(route: dict) -> list[str]:
    """Why a route counts as having failures."""
    codes = set(route["failed"].values())
    if route["first"] is None and len(route["nothing"]) >= NOTHING_FAILS:
        codes.add(NOTHING_ACCEPTED)
    return sorted(codes)


def failed(proof: dict) -> bool:
    return any(_codes(proof[via]) for via, _ in ROUTES) or any(proof["unknown"].values())


def findings(proof: dict) -> list[str]:
    """Each distinct failure, once: "website: <code>", "route unknown: <code>"."""
    found = {f"{word}: {code}" for via, word in ROUTES for code in _codes(proof[via])}
    return sorted(found | {f"route unknown: {code}" for code in proof["unknown"].values() if code})


# ---- wording (draft, needs the owner's approval) ----

def _local(ts: float, offset_hours) -> datetime:
    return datetime.fromtimestamp(ts, timezone.utc) + timedelta(
        hours=offset_hours(datetime.fromtimestamp(ts, timezone.utc).date()))


def clock(ts: float, offset_hours) -> str:
    """"2:33 PM" in America/Chicago; `offset_hours` is handler._chicago_offset_hours."""
    t = _local(ts, offset_hours)
    return f"{t.hour % 12 or 12}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"


def _day(ts: float, offset_hours) -> str:
    t = _local(ts, offset_hours)
    return f"{t:%b} {t.day}"


def _uploads(n: int) -> str:
    return f"{n} upload" if n == 1 else f"{n} uploads"


def line(proof: dict, deployed: float, now: float, offset_hours) -> str:
    cut = deployed < now - KEEP_S   # older results are gone, so "not seen" and "first" mean nothing
    release_day = _day(deployed, offset_hours)
    parts = []
    for via, word in ROUTES:
        route = proof[via]
        first, codes, nothing = route["first"], _codes(route), len(route["nothing"])
        why = ", ".join(codes)
        if first is not None:
            text = f"{word} proven"
            if not cut:
                day = _day(first, offset_hours)
                day = "" if day == release_day else f"{day}, "
                text += f" (first {day}{clock(first, offset_hours)})"
            if codes:
                text += f", but {_uploads(len(route['failed']))} failed ({why})"
        elif codes:
            text = f"{word} FAILED ({why})"
        elif cut:
            text = f"{word} can't be told (upload results are only kept 7 days)"
        else:
            text = f"{word} not proven yet (no completed upload seen)"
        if nothing and NOTHING_ACCEPTED not in codes:
            text += f", {_uploads(nothing)} with nothing accepted"
        parts.append(text)
    unknown = proof["unknown"]
    if unknown:
        why = sorted({c for c in unknown.values() if c})
        parts.append(f"{_uploads(len(unknown))} with no route recorded"
                     + (f" (failed: {', '.join(why)})" if why else ""))
    return (f"Uploads since the last release ({release_day}, {clock(deployed, offset_hours)}): "
            f"{', '.join(parts)}.")


def unchecked_line(error: str) -> str:
    return f"Uploads since the last release: could not check ({error})."
