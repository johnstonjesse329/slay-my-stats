"""
Which game versions a run can be trusted to come from.

A run is never hidden for its version. It is published either way; this module only decides
whether its version is CONFIRMED (otherwise the site tags the run "Unverified"). A version is
confirmed when
  - the bundle has its game-data snapshot or an approved mapping (BUILD.<v> in known_ids), or
  - a mod upload reported it with a Steam build id that Steam lists as the current build of a
    public branch (public or public-beta), or
  - a deploy sealed it from the real game files (tools/deploy.py, `seal`).

The registry (S3 `builds/registry.json`, gzip JSON, grow-only) keeps what was confirmed:

    {"versions": {"v0.115.0": {"build_ids": ["27301894"], "branch": "public-beta",
                               "first_seen": ts, "source": "steam" | "files", "sealed": bool}},
     "lookups":  {"<build id>": {"ok": bool, "at": ts}},
     "conflicts": {"<version>|<build id>": {"paired": "<other version>", "at": ts}}}

There is no polling: Steam is asked once per new build id (a failed question again only after an
hour), from the upload that reported it. A build id already paired with another version is a
conflict and confirms nothing.
"""
import functools
import gzip
import json
import re
import time
import urllib.request

REGISTRY_KEY = "builds/registry.json"
PUBLIC_KEY = "users/_versions.json.gz"  # the confirmed versions, readable by the site
RETRIES = 5
LOOKUP_RETRY_SECONDS = 3600
STEAM_APP_INFO = "https://api.steamcmd.net/v1/info/2868840"
PUBLIC_BRANCHES = ("public", "public-beta")
LOOKUP_TIMEOUT = 3
MAX_VERSIONS = 500
MAX_BUILD_IDS = 20
MAX_CONFLICTS = 200
VERSION_RE = re.compile(r"^v\d{1,3}(?:\.\d{1,4}){1,3}$")
BUILD_ID_RE = re.compile(r"^\d{1,12}$")


class Conflict(Exception):
    """Raised by the store when the registry changed between read and write (handler.StoreConflict)."""


def empty() -> dict:
    return {"versions": {}, "lookups": {}, "conflicts": {}}


def _pack(doc) -> bytes:
    return gzip.compress(json.dumps(doc, separators=(",", ":")).encode("utf-8"), compresslevel=6, mtime=0)


def _unpack(raw: bytes) -> dict:
    doc = json.loads(gzip.decompress(raw))
    out = empty()
    if isinstance(doc, dict):
        for k in out:
            if isinstance(doc.get(k), dict):
                out[k] = doc[k]
    return out


def clean_claim(steam_build) -> tuple[str, str] | None:
    """(version, build id) from a run's `steam_build`, or None when it isn't a well-formed claim."""
    if not isinstance(steam_build, dict):
        return None
    version, bid = steam_build.get("version"), steam_build.get("build_id")
    if isinstance(bid, bool) or not isinstance(bid, (int, str)):
        return None
    bid = str(bid)
    if not isinstance(version, str) or not VERSION_RE.match(version) or not BUILD_ID_RE.match(bid):
        return None
    return version, bid


def merge(a: dict, b: dict) -> dict:
    """The union of two registries; never drops a version, build id, lookup success or conflict."""
    out = empty()
    for src in (a, b):
        for v, e in (src.get("versions") or {}).items():
            if not isinstance(e, dict):
                continue
            cur = out["versions"].setdefault(v, {"build_ids": [], "sealed": False})
            for bid in e.get("build_ids") or []:
                if bid not in cur["build_ids"]:
                    cur["build_ids"].append(bid)
            if e.get("sealed"):
                cur["sealed"] = True
            if "first_seen" in e:
                cur["first_seen"] = min(cur.get("first_seen", e["first_seen"]), e["first_seen"])
            for k in ("branch", "source"):
                if e.get(k) and (k not in cur or e.get("sealed")):
                    cur[k] = e[k]
            if e.get("source") == "files":
                cur["source"] = "files"
        for bid, e in (src.get("lookups") or {}).items():
            if not isinstance(e, dict):
                continue
            cur = out["lookups"].get(bid)
            if cur is None or (e.get("ok") and not cur.get("ok")) or (
                    bool(e.get("ok")) == bool(cur.get("ok")) and e.get("at", 0) > cur.get("at", 0)):
                out["lookups"][bid] = dict(e)
        for k, e in (src.get("conflicts") or {}).items():
            out["conflicts"].setdefault(k, dict(e) if isinstance(e, dict) else {})
    for e in out["versions"].values():
        e["build_ids"] = sorted(e["build_ids"])
    return out


def steam_branches(get=None) -> dict | None:
    """{branch: build id} for the public branches Steam lists, or None on any failure. The answer is
    untrusted input: validated by type, size-capped, and never allowed to raise."""
    try:
        if get is None:
            req = urllib.request.Request(STEAM_APP_INFO, headers={"User-Agent": "slay-my-stats"})
            with urllib.request.urlopen(req, timeout=LOOKUP_TIMEOUT) as resp:
                text = resp.read(4_000_000).decode("utf-8", "replace")
        else:
            text = get(STEAM_APP_INFO)
        doc = json.loads(text)
        branches = doc["data"]["2868840"]["depots"]["branches"]
        out = {}
        for name in PUBLIC_BRANCHES:
            bid = branches[name]["buildid"] if isinstance(branches.get(name), dict) else None
            if isinstance(bid, (str, int)) and not isinstance(bid, bool) and BUILD_ID_RE.match(str(bid)):
                out[name] = str(bid)
        return out
    except Exception:  # noqa: BLE001 -- anything Steam or the network sends back
        return None


class Registry:
    """The registry as one upload (or rebuild) sees it: read once, extended in memory by what its
    runs report, saved once with `save()`. `fetch` asks Steam and returns {branch: build id} or None."""

    def __init__(self, store, known: frozenset | None = None, fetch=steam_branches, now=time.time,
                 conflict=Conflict):
        self.store, self.known, self.fetch, self.now = store, known, fetch, now
        self.conflict = conflict
        self.doc = empty()
        self._loaded = False
        self.dirty = False
        self.unverified: dict[str, int] = {}   # version -> runs this session published unverified
        self.conflicts: list[dict] = []        # claims refused for a pairing clash, this session
        self.lookups = 0
        self._branches = None   # Steam's answer, asked at most once per registry (one upload or rebuild)
        self._asked = False

    def _load(self):
        if not self._loaded:
            self._loaded = True
            try:
                got = self.store.get(REGISTRY_KEY)
                if got:
                    self.doc = _unpack(got[0])
            except Exception:  # noqa: BLE001 -- an unreadable registry confirms nothing; runs still publish
                self.doc = empty()

    # --- what a bundle's known IDs say (snapshots and approved mappings) -----------------------

    def known_version(self, build) -> bool:
        """True when the bundle has this build's snapshot or mapping, or has no snapshots to judge by,
        or the build is older than the first snapshot (the game had it then; it draws with the
        earliest data)."""
        return not self.known or not has_no_snapshot(build, self.known)

    # --- the question -----------------------------------------------------------------------------

    def confirmed(self, build, steam_build) -> bool:
        """Whether a run of this build (its `build_id`) with this `steam_build` claim (or None) is
        on a confirmed version. Asks Steam at most once for a build id."""
        if self.known_version(build):
            return True
        self._load()
        claim = clean_claim(steam_build)
        versions = self.doc["versions"]
        if claim is not None and claim[0] == build:
            version, bid = claim
            paired = [v for v, e in versions.items() if bid in e.get("build_ids", []) and v != version]
            if paired:
                self._conflict(version, bid, paired[0])
                return False
            entry = versions.get(version)
            if entry is None or bid not in entry.get("build_ids", []):
                self._ask_steam(version, bid)
        entry = versions.get(build)
        return bool(entry and (entry.get("build_ids") or entry.get("sealed")))

    def _conflict(self, version, bid, other):
        key = f"{version}|{bid}"
        if key not in self.doc["conflicts"] and len(self.doc["conflicts"]) < MAX_CONFLICTS:
            self.doc["conflicts"][key] = {"paired": other, "at": int(self.now())}
            self.dirty = True
            self.conflicts.append({"version": version, "buildId": bid, "pairedWith": other})
            print(json.dumps({"version_conflict": version, "buildId": bid, "pairedWith": other}))

    def _ask_steam(self, version, bid):
        seen = self.doc["lookups"].get(bid)
        now = self.now()
        if seen and (seen.get("ok") or now - seen.get("at", 0) < LOOKUP_RETRY_SECONDS):
            return
        self.lookups += 1
        if not self._asked:
            self._asked, self._branches = True, self.fetch()
        branches = self._branches
        self.dirty = True
        match = next((name for name, b in (branches or {}).items() if b == bid), None)
        self.doc["lookups"][bid] = {"ok": bool(match), "at": int(now)}
        if not match:
            return
        versions = self.doc["versions"]
        if version not in versions and len(versions) >= MAX_VERSIONS:
            return
        entry = versions.setdefault(version, {"build_ids": [], "branch": match, "first_seen": int(now),
                                              "source": "steam", "sealed": False})
        if bid not in entry["build_ids"] and len(entry["build_ids"]) < MAX_BUILD_IDS:
            entry["build_ids"].append(bid)
            entry["build_ids"].sort()

    def note_unverified(self, build):
        if isinstance(build, str) and VERSION_RE.match(build):
            self.unverified[build] = self.unverified.get(build, 0) + 1

    # --- saving -----------------------------------------------------------------------------------

    def save(self):
        """Merge what this session learned onto the stored registry and write it conditionally,
        retrying when another writer got in first. A failure here never fails the upload, but it is
        logged as {"registry_save_failed": ...} so the loss is seen."""
        if not self.dirty:
            return
        why = "retries_exhausted"
        for _ in range(RETRIES):
            try:
                got = self.store.get(REGISTRY_KEY)
                stored = _unpack(got[0]) if got else empty()
                merged = merge(stored, self.doc)
                if not (got and merged == stored):
                    self.store.put(REGISTRY_KEY, _pack(merged), {}, got[2] if got else None)
                self.doc = merged
                self.publish(merged)
                why = None
                break
            except self.conflict:
                continue
            except Exception as exc:  # noqa: BLE001
                why = type(exc).__name__
                break
        if why:
            print(json.dumps({"registry_save_failed": why}))
        self.dirty = False

    def publish(self, doc):
        """Write the public list of confirmed versions (see publish_confirmed)."""
        publish_confirmed(self.store, doc, self.conflict)


def confirmed_versions(doc) -> list[str]:
    """Versions the registry confirms: any with a Steam-paired build id, or sealed from the files."""
    return sorted(v for v, e in doc["versions"].items() if e.get("build_ids") or e.get("sealed"))


def publish_confirmed(store, doc, conflict=Conflict):
    """Write users/_versions.json.gz, {"confirmed": [...]}, which the site reads to drop the Unverified
    tag from runs whose version has been confirmed since they were stored. Grow-only: merged with what
    is there, conditional put, retried on conflict."""
    for _ in range(RETRIES):
        got = store.get(PUBLIC_KEY)
        have = []
        if got:
            try:
                have = json.loads(gzip.decompress(got[0])).get("confirmed") or []
            except (OSError, ValueError, AttributeError):
                have = []
        merged = sorted(set(v for v in have if isinstance(v, str) and VERSION_RE.match(v)) | set(confirmed_versions(doc)))
        if got and merged == have:
            return
        try:
            store.put(PUBLIC_KEY, _pack({"confirmed": merged}), {}, got[2] if got else None)
            return
        except conflict:
            continue


@functools.lru_cache(maxsize=8)
def snapshot_info(known) -> tuple:
    """(set of BUILD.* names, key of the first snapshot or None) for a known-IDs frozenset, computed once
    per set: callers ask per run, and per offered card in the stats tally."""
    names = frozenset(k for k in known if k.startswith("BUILD."))
    keys = [_key(k[len("BUILD."):]) for k in names]
    return names, (min(keys) if keys else None)


def has_no_snapshot(build, known) -> bool:
    """True when `known` lists game-data snapshots and this build is neither one of them, nor approved,
    nor older than the first (an older build draws with the earliest data)."""
    names, first = snapshot_info(known)
    key = _key(build)
    if not names or not key or f"BUILD.{build}" in names:
        return False
    return key >= first


def _key(v) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", v if isinstance(v, str) else ""))


def seal(store, builds: dict, now=time.time, conflict=Conflict) -> list[str]:
    """Record versions as sealed from the real game files: `builds` is {version: Steam build id or
    None}. A version whose registry entry pairs it with build ids that exclude the files' build id
    gets the files' id added, and a warning line comes back. Never raises on a clash; returns the
    warnings."""
    warnings = []
    for _ in range(RETRIES):
        warnings = []
        got = store.get(REGISTRY_KEY)
        stored = _unpack(got[0]) if got else empty()
        add = empty()
        for version, bid in builds.items():
            bid = str(bid) if bid not in (None, "") else None
            have = stored["versions"].get(version)
            if have and bid and have.get("build_ids") and bid not in have["build_ids"]:
                warnings.append(f"WARNING: {version} is paired with Steam build ids {have['build_ids']} "
                                f"but its game files are build {bid}; added {bid}")
            add["versions"][version] = {"build_ids": [bid] if bid else [], "sealed": True,
                                        "source": "files", "first_seen": int(now())}
        merged = merge(stored, add)
        if got and merged == stored:
            publish_confirmed(store, merged, conflict)
            return warnings
        try:
            store.put(REGISTRY_KEY, _pack(merged), {}, got[2] if got else None)
            publish_confirmed(store, merged, conflict)
            return warnings
        except conflict:
            continue
    raise RuntimeError("the build registry kept changing; seal not written")
