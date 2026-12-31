"""Which stats snapshot the in-game mod used for each run it uploaded, checked against ours.

The mod downloads the daily pack (mod_pack.py, mod/v1/pack.json.gz) and rates a run against it.
When that download fails the mod keeps rating on an old copy, so its ratings drift from the site's.
Each run the mod uploads carries a small record of what it used; the ingest compares it with the
current pack and keeps an owner-only note per upload (analytics/snapshots/, never served); the
morning digest reports the counts, and alerts on trouble in the newest published mod version. Nothing here reaches a public page, file or
profile, and nothing here may reject or delay an upload: every read is bounded, anything of the
wrong type is ignored, and the callers swallow errors.

The record, as the mod sends it (at "slay_my_stats_mod"."health"."snapshot"; every key optional):

    {"source": "downloaded" | "shipped" | "none", "built": <pack build time, unix seconds>,
     "id": <short hash of the pack bytes>, "ageDays": <number>, "lastUpdate": <text>,
     "failed": <consecutive failed updates>, "override": <address host, when one was set>}

The pack side is mod/v1/pack.meta.json.gz (gzip JSON like every file here), {"built", "id"}, written beside the pack by
mod_pack.publish (id: the first 10 hex digits of the SHA-256 of pack.json.gz as stored).

Classes (CLASSES): "current", "stale", "bad", "unknown", "override". "unchecked" counts runs that
could be judged only against a pack we have no meta for; it is never reported as trouble.
"""
import gzip
import json
import re
import time
import urllib.request

import spirenet

# The mod's manifest on its main branch: "version" is the newest published one.
PUBLISHED_URL = "https://raw.githubusercontent.com/johnstonjesse329/slay-my-stats-mod/main/SlayMyStats.json"
PACK_META_KEY = "mod/v1/pack.meta.json.gz"
NOTE_PREFIX = "analytics/snapshots/"
CLASSES = ("current", "stale", "bad", "unknown", "override", "unchecked")
TROUBLE = ("stale", "bad", "override")
MAX_AGE_S = 2 * 86400        # a pack older than this at the time the run ended is stale
MAX_FUTURE_S = 86400         # a build time this far ahead is clock skew; beyond it, garbage
TS_LIMIT = 4102444800        # 2100-01-01: anything later is not a time
MAX_CASES_PER_UPLOAD = 10
MAX_CASES_REPORTED = 20
MAX_VERSIONS = 12
MAX_ID = 32
_VERSION = re.compile(r"[A-Za-z0-9._+-]{1,24}")
_HOST = re.compile(r"[A-Za-z0-9._:-]{1,80}")
_ID = re.compile(r"[A-Za-z0-9]{1,%d}" % MAX_ID)


def _int(v) -> int | None:
    """A whole number from an int or a float, never a bool."""
    if isinstance(v, bool):
        return None
    if isinstance(v, float) and v == v and abs(v) < TS_LIMIT * 2:
        return int(v)
    return v if isinstance(v, int) and abs(v) < TS_LIMIT * 2 else None


def read_record(data: dict):
    """(mod version, record) from a run's "slay_my_stats_mod", or None when the run has no such
    object (a run the mod never watched: not counted). The record is None when the mod sent
    none. Only the keys used are kept, each of the right type, or None."""
    mod = data.get("slay_my_stats_mod") if isinstance(data, dict) else None
    if not isinstance(mod, dict):
        return None
    version = mod.get("version")
    version = version if isinstance(version, str) and _VERSION.fullmatch(version) else "?"
    health = mod.get("health")
    snap = health.get("snapshot") if isinstance(health, dict) else None
    if not isinstance(snap, dict):
        return version, None
    ident = snap.get("id")
    override = snap.get("override")
    return version, {
        "source": snap.get("source") if snap.get("source") in ("downloaded", "shipped", "none") else None,
        "built": _int(snap.get("built")),
        "id": ident if isinstance(ident, str) and _ID.fullmatch(ident) else None,
        "override": (override if isinstance(override, str) and _HOST.fullmatch(override) else "?")
        if override not in (None, "", False) else None,
    }


def classify(record: dict | None, ended: int, pack: dict | None) -> str:
    """The class of one run. `ended` is when the run ended; `pack` the current {"built", "id"} or None."""
    if record is None:
        return "unknown"
    if record["override"]:
        return "override"
    built = record["built"]
    if built is None or built <= 0 or built >= TS_LIMIT:
        return "bad"
    if pack is None:
        return "unchecked"
    if record["id"] and record["id"] == pack["id"]:
        return "current"
    # Judged against the pack as it was when the run ended: a run uploaded late is not stale for
    # using the pack that was current then, so the reference is the earlier of now and the end.
    ref = min(pack["built"], ended)
    if built > ref + MAX_FUTURE_S:
        return "bad"
    return "current" if built >= ref - MAX_AGE_S else "stale"


def read_pack_meta(store) -> dict | None:
    """The current pack's {"built": int, "id": str} from its meta file, or None."""
    try:
        got = store.get(PACK_META_KEY)
        meta = json.loads(gzip.decompress(got[0])) if got else None
    except (OSError, ValueError, EOFError):
        return None
    if not isinstance(meta, dict):
        return None
    built, ident = _int(meta.get("built")), meta.get("id")
    if built is None or built <= 0 or not isinstance(ident, str):
        return None
    return {"built": built, "id": ident}


def upload_note(runs, pack: dict | None, slug: str | None, now: float) -> dict | None:
    """The private note for one upload, from [(ended, version, record)] of the runs it added,
    or None when there are none. {"at", "slug", "versions": {version: {class: n}},
    "cases": [{"class", "run", "v"}]} with at most MAX_CASES_PER_UPLOAD cases."""
    versions, cases = {}, []
    for ended, version, record in runs:
        c = classify(record, ended, pack)
        if version not in versions and len(versions) >= MAX_VERSIONS:
            version = "?"
        counts = versions.setdefault(version, {})
        counts[c] = counts.get(c, 0) + 1
        if c in TROUBLE and len(cases) < MAX_CASES_PER_UPLOAD:
            cases.append({"class": c, "run": ended, "v": version})
    if not versions:
        return None
    return {"at": int(now), "slug": slug, "versions": versions, "cases": cases}


def put_note(store, upload_id: str, note: dict | None) -> None:
    if note:
        store.put(f"{NOTE_PREFIX}{upload_id}.json.gz", gzip.compress(json.dumps(note).encode(), mtime=0), {}, None)


def report_data(store, now: float, window: float = 86400) -> dict | None:
    """The last window's notes added up for the digest: {"versions": {version: {class: n}},
    "trouble": {class: n}, "cases": [{"class", "slug", "run"}, plus "v" (mod version) when the note has it]} or None when no mod run was
    checked. Reads only what the listing dates inside the window; unreadable notes are skipped."""
    versions, trouble, cases = {}, {c: 0 for c in TROUBLE}, []
    for key, modified in store.list_modified(NOTE_PREFIX):
        if not now - window <= modified < now:
            continue
        try:
            got = store.get(key)
            note = json.loads(gzip.decompress(got[0])) if got else None
        except (OSError, ValueError, EOFError):
            continue
        if not isinstance(note, dict) or not isinstance(note.get("versions"), dict):
            continue
        for version, counts in note["versions"].items():
            if not isinstance(counts, dict) or not isinstance(version, str):
                continue
            for c, n in counts.items():
                if c in CLASSES and isinstance(n, int) and not isinstance(n, bool) and n > 0:
                    into = versions.setdefault(version[:24], {})
                    into[c] = into.get(c, 0) + n
                    if c in trouble:
                        trouble[c] += n
        slug = note.get("slug") if isinstance(note.get("slug"), str) else "?"
        for case in note.get("cases") if isinstance(note.get("cases"), list) else []:
            if isinstance(case, dict) and case.get("class") in TROUBLE and _int(case.get("run")) is not None:
                cases.append({"class": case["class"], "slug": slug[:60], "run": _int(case["run"])})
                if isinstance(case.get("v"), str):
                    cases[-1]["v"] = case["v"][:24]
    if not versions:
        return None
    return {"versions": versions, "trouble": trouble, "cases": cases, "casesTotal": len(cases)}


def _version_key(v: str):
    return [int(p) if p.isdigit() else 0 for p in re.split(r"[.+-]", v)]


def _parsed(version: str) -> tuple | None:
    """A version with or without its "v" as numbers, or None when it is not a plain one."""
    try:
        return spirenet.parse_version(version if version.startswith("v") else f"v{version}")
    except spirenet.SpirenetError:
        return None


def published_version(urlopen=None) -> str | None:
    """The newest published mod version, e.g. "v0.0.22", or None when it can't be read (logged;
    the alert then covers every version)."""
    urlopen = urlopen or urllib.request.urlopen
    try:
        with spirenet._open(urlopen, PUBLISHED_URL) as resp:
            version = json.loads(resp.read(spirenet.MAX_BYTES))["version"]
        spirenet.parse_version(version)
        return version
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"published_mod_version_failed": type(e).__name__}))
        return None


def mark_published(data: dict | None, urlopen=None) -> None:
    """Put the newest published version in `data` as "published". Only asked for when there is
    trouble to judge."""
    if data and any(data["trouble"].values()):
        data["published"] = published_version(urlopen)


def version_alerts(data: dict, version: str | None) -> bool:
    """Whether trouble in this mod version raises the alert: it is the newest published one, or
    that one is not known."""
    if version is None:
        return False
    published = data.get("published")
    return not published or _parsed(version) == _parsed(published)


def alert_line(data: dict | None) -> str | None:
    """The one line put at the top of the digest when the newest published mod version has stale,
    bad or override runs; any version's when the newest is not known."""
    if not data:
        return None
    trouble, named = data["trouble"], ""
    if data.get("published"):
        found = [counts for v, counts in data["versions"].items() if version_alerts(data, v)]
        trouble = {c: sum(counts.get(c, 0) for counts in found) for c in TROUBLE}
        named = f" on mod {data['published']}"
    if not any(trouble.values()):
        return None
    parts = ", ".join(f"{n} {c}" for c, n in trouble.items() if n)
    # "published" is there but empty when mark_published asked and could not read it.
    unread = (" (newest mod version could not be read, so all versions are counted)"
              if "published" in data and not data["published"] else "")
    return f"MOD SNAPSHOT MISMATCH: {parts} run(s){named} rated on a snapshot that is not the current one{unread}."


def shown_cases(data: dict) -> list[dict]:
    """The cases the digest lists: those of an alerting version first, so older versions' cases
    can't push them past MAX_CASES_REPORTED."""
    return sorted(data["cases"], key=lambda c: not version_alerts(data, c.get("v")))[:MAX_CASES_REPORTED]


def ordered_versions(data: dict) -> list[tuple[str, dict]]:
    return sorted(data["versions"].items(), key=lambda kv: _version_key(kv[0]), reverse=True)


def section(data: dict | None, domain: str) -> tuple[str, str] | None:
    """(headline, text) for the plain-text digest, or None when nothing was checked."""
    if not data:
        return None
    lines = []
    for version, counts in ordered_versions(data):
        lines.append(f"mod {version}: " + ", ".join(f"{counts[c]} {c}" for c in CLASSES if counts.get(c)))
    if data["cases"]:
        lines.append("")
        shown = shown_cases(data)
        for case in shown:
            lines.append(f"{case['class']}: https://{domain}/u/{case['slug']} run {case['run']}")
        more = data["casesTotal"] - len(shown)
        if more > 0:
            lines.append(f"... and {more} more")
    return "Mod snapshot check", "\n".join(lines)
