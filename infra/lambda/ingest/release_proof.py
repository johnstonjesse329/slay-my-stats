"""Whether a real mod upload and a real website upload have completed since the live release.

The one definition of that proof, shared by the morning digest (handler.py) and the PC watcher
(tools/upload_watch.py), and the one place its wording lives. No AWS or network code: the caller hands in a
store (get, list_modified) and how to unpack an object.

An upload is a stored result (users/_uploads/<id>) joined to the note kept when its upload URL was handed out
(analytics/<YYYY-MM>/<id>, handler.record_upload). It counts for a route only if the note says the URL was handed
out at or after the deploy. One with no usable note is "route unknown" and is never credited to a route.

A route is proven by a "done" result with runs added, already there, or held for content the game data lacks
(the upload was read and stored). It failed on a "failed" result, or a "done" one with nothing accepted and
something rejected. A later success never erases a failure.
"""
from datetime import datetime, timedelta, timezone

KEEP_S = 7 * 24 * 3600   # upload results expire after this (the data bucket's users/_uploads/ rule)
RESULTS = "users/_uploads/"
ROUTES = (("mod", "mod"), ("site", "website"))   # the note's "via" -> the word in the line
NOTHING_ACCEPTED = "nothing accepted"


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


def collect(store, start: float, unpack, seen: dict | None = None) -> list[tuple]:
    """(upload id, result's modified time, result, note or None) of each result modified from `start` on.
    `seen` ({upload id: modified}) leaves out the ones already read. A read that fails raises: a result
    that can't be read could be a failure."""
    out = []
    for key, modified in store.list_modified(RESULTS):
        upload_id = key.rsplit("/", 1)[-1].split(".", 1)[0]
        if modified < start or (seen or {}).get(upload_id) == modified:
            continue
        got = store.get(key)
        if got is None:   # expired since the listing
            continue
        out.append((upload_id, modified, unpack(got[0]), _note(store, upload_id, modified, unpack)))
    return out


def classify(result: dict) -> tuple[str, str | None] | None:
    """("proven", None), ("failed", code), or None when the result shows neither."""
    status = result.get("status")
    if status == "failed":
        return "failed", str(result.get("error") or "unknown")
    if status != "done":
        return None
    if result.get("added", 0) + result.get("duplicates", 0) > 0:
        return "proven", None
    if result.get("rejected", 0) > 0:
        return "failed", NOTHING_ACCEPTED
    return ("proven", None) if result.get("held", 0) > 0 else None


def new_proof() -> dict:
    """What has been seen so far (JSON-able). "unknown": {upload id: error code or None}."""
    return {**{via: {"first": None, "failed": {}} for via, _ in ROUTES}, "unknown": {}}


def add(proof: dict, deployed: float, items) -> dict:
    """Merge collect()'s items into `proof`. Nothing already seen is taken away."""
    for upload_id, modified, result, note in items:
        verdict = classify(result)
        if verdict is None:
            continue
        kind, code = verdict
        note = note or {}
        via, at = note.get("via"), note.get("at")
        if via in dict(ROUTES) and isinstance(at, (int, float)):
            if at < deployed:
                continue
            route = proof[via]
            if kind == "failed":
                route["failed"][upload_id] = code
            else:
                route["first"] = modified if route["first"] is None else min(route["first"], modified)
        elif modified >= deployed:
            proof["unknown"][upload_id] = code
    return proof


def all_proven(proof: dict) -> bool:
    return all(proof[via]["first"] is not None for via, _ in ROUTES)


def failed(proof: dict) -> bool:
    return any(proof[via]["failed"] for via, _ in ROUTES) or any(proof["unknown"].values())


def findings(proof: dict) -> list[str]:
    """Each distinct failure of a route, once: "website: <code>"."""
    return sorted({f"{word}: {code}" for via, word in ROUTES for code in proof[via]["failed"].values()})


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
        first, codes = proof[via]["first"], proof[via]["failed"]
        why = ", ".join(sorted(set(codes.values())))
        if first is not None:
            text = f"{word} proven"
            if not cut:
                day = _day(first, offset_hours)
                day = "" if day == release_day else f"{day}, "
                text += f" (first {day}{clock(first, offset_hours)})"
            if codes:
                text += f", but {_uploads(len(codes))} failed ({why})"
        elif codes:
            text = f"{word} FAILED ({why})"
        elif cut:
            text = f"{word} can't be told (upload results are only kept 7 days)"
        else:
            text = f"{word} not proven yet (no completed upload seen)"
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
