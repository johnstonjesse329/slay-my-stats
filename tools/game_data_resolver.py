"""One place that answers "what did card / relic X mean in the build this run was played on?".

Every per-run analysis (run database, telemetry derivation, mod pack tallies) goes through
`resolve()` instead of reading the top-level card_data.json / relic_data.json, which is only the
newest stable build's data. The snapshots are game_builds/<build>.json (tools/game_builds.py).

    resolve(build, "card", "CARD.ABRASIVE") -> Resolution

`outcome` is exactly one of:

  exact          the run's own build has a snapshot and holds the ID
  mapped         the build has no snapshot but the owner approved a mapping to one
                 (tools/game_builds_policy.json); `resolved_build` and `mapping` say which
  unknown_build  no snapshot and no approved mapping (or no build recorded): no record
  missing_id     the (resolved) snapshot does not hold the ID, e.g. a removed card: no record

It never falls back to the latest data on its own (unlike the page-drawing rule in
game_builds.resolve, which only draws). Callers keep the observation and carry the outcome.

The record is the ANALYSIS PAYLOAD: only the fields analysis reads (cost, type, rarity, pool,
target, keywords, upgrade vars; for relics rarity and vars). `version` is a hash of that payload:
the same ID with the same payload hash is the same card version in every build; different hashes
must not be pooled. Text and art changes alone do not change it.
"""
from __future__ import annotations

import functools
import hashlib
import json
import sys
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import game_builds as gb  # noqa: E402

OUTCOMES = ("exact", "mapped", "unknown_build", "missing_id")
CARD_FIELDS = ("type", "rarity", "pool", "energy", "energyUpgraded", "costsX", "stars", "starsX",
               "maxUpgradeLevel", "multiplayerOnly", "keywords", "keywordsUpgraded", "vars", "varsUpgraded")
RELIC_FIELDS = ("rarity", "vars")
POTION_FIELDS = ("rarity", "vars")
KINDS = {"card": ("cardData", CARD_FIELDS), "relic": ("relicData", RELIC_FIELDS),
         "potion": ("potionData", POTION_FIELDS)}
# Status / Curse cards: what an enemy puts in a deck to cost a draw (telemetry junk count).
JUNK_RARITY = ("Status", "Curse")
JUNK_POOL = ("status", "curse")


class Resolution(NamedTuple):
    outcome: str
    resolved_build: str | None
    mapping: str | None  # "<run build> -> <snapshot build>" for a mapped outcome
    record: dict | None
    version: str | None  # payload hash


def normalise(value):
    """Canonical form of a payload: integral floats become ints (4.0 -> 4), strings are stripped with
    whitespace runs collapsed, dict key order is irrelevant (json sorts keys when hashing)."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float):
        return int(value) if value == value and abs(value) != float("inf") and value == int(value) else value
    if isinstance(value, str):
        return " ".join(value.split())
    if isinstance(value, dict):
        return {str(k): normalise(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalise(v) for v in value]
    return value


def payload_version(payload: dict) -> str:
    """The card version: a hash of the normalised payload (one definition, also used by build_card_versions)."""
    canon = json.dumps(normalise(payload), sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canon.encode()).hexdigest()[:12]


class Resolver:
    def __init__(self, root: Path = gb.ROOT, policy: dict | None = None):
        self.root = Path(root)
        self.policy = policy or gb.load_policy(self.root / "tools" / "game_builds_policy.json")
        self.builds = set(gb.snapshots(self.root))
        self._snap: dict[str, dict] = {}
        self._payload: dict[tuple[str, str], dict] = {}

    # -- which snapshot a run's build uses
    def build_data(self, build) -> tuple[str, str | None, str | None]:
        """(outcome, resolved_build, mapping) for a run's build: exact / mapped / unknown_build."""
        if build in self.builds:
            return "exact", build, None
        mapped = self.policy["mappings"].get(build) if build else None
        if mapped in self.builds:
            return "mapped", mapped, f"{build} -> {mapped}"
        return "unknown_build", None, None

    def _load(self, build: str) -> dict:
        if build not in self._snap:
            snap = json.loads((self.root / gb.BUILDS_DIR / f"{build}.json").read_text(encoding="utf-8"))
            catalog = snap.get("catalog") or {}
            targets = gb.card_targets(snap)
            if gb.is_data_only(snap):
                # The JSON-only data lacks the raw target and multiplayerOnly: lend them from the nearest
                # snapshot with art, so an unchanged card keeps its version hash across builds.
                src = gb.nearest_art(build, self.root)
                if src:
                    ref = self._load(src)
                    targets = {i: t for i, t in ref["targets"].items() if i in catalog.get("cardData", {})}
                    cards = {i: (dict(c, multiplayerOnly=ref["catalog"]["cardData"][i]["multiplayerOnly"])
                                 if "multiplayerOnly" not in c and ref["catalog"].get("cardData", {}).get(i, {}).get("multiplayerOnly")
                                 else c) for i, c in catalog.get("cardData", {}).items()}
                    catalog = dict(catalog, cardData=cards)
            self._snap[build] = {"catalog": catalog, "targets": targets}
        return self._snap[build]

    def payload(self, snapshot_build: str, kind: str, item: str) -> dict | None:
        key = (snapshot_build, item)
        if key not in self._payload:
            table, fields = KINDS[kind]
            snap = self._load(snapshot_build)
            rec = (snap["catalog"].get(table) or {}).get(item)
            if rec is None:
                self._payload[key] = None
            else:
                p = {f: rec.get(f) for f in fields}
                if kind == "card" and item in snap["targets"]:
                    p["target"] = snap["targets"][item]
                self._payload[key] = p
        return self._payload[key]

    def ids(self, snapshot_build: str, kind: str) -> list[str]:
        return list((self._load(snapshot_build)["catalog"].get(KINDS[kind][0]) or {}))

    def titles(self, snapshot_build: str, kind: str) -> dict:
        return {i: r.get("title") for i, r in (self._load(snapshot_build)["catalog"].get(KINDS[kind][0]) or {}).items()}

    def card_data(self, snapshot_build: str) -> dict:
        """The snapshot's raw cardData (text and all), for tables that read more than the analysis payload."""
        return self._load(snapshot_build)["catalog"].get("cardData") or {}

    def relic_data(self, snapshot_build: str) -> dict:
        return self._load(snapshot_build)["catalog"].get("relicData") or {}

    def per_build_tables(self, make) -> tuple[dict, dict]:
        """({build: key}, {key: table}) for the Lambda bundle: `make(snapshot build)` is the compact table,
        one per snapshot, deduped by payload_version (builds with equal tables share one). An approved mapping
        reuses its target's key. A build in neither map is "unknown_build" there."""
        builds, tables = {}, {}
        for b in sorted(self.builds, key=lambda x: (gb.build_key(x) or 0, x)):
            table = make(b)
            key = payload_version(table)
            tables.setdefault(key, table)
            builds[b] = key
        for b, target in sorted(self.policy["mappings"].items()):
            if target in builds and b not in builds:
                builds[b] = builds[target]
        return builds, tables

    def resolve(self, build, kind: str, item: str) -> Resolution:
        outcome, resolved, mapping = self.build_data(build)
        if resolved is None:
            return Resolution("unknown_build", None, None, None, None)
        p = self.payload(resolved, kind, item)
        if p is None:
            return Resolution("missing_id", resolved, mapping, None, None)
        return Resolution(outcome, resolved, mapping, p, payload_version(p))

    def junk_ids(self, build) -> tuple[frozenset, str]:
        """(Status / Curse card ids for the run's build, outcome). With no usable build the set holds
        the ids that are junk in EVERY snapshot carrying them and never a non-junk card in any:
        an explicit, build-independent verdict, reported as outcome "unknown_build"."""
        outcome, resolved, _ = self.build_data(build)
        if resolved is not None:
            return frozenset(self._junk(resolved)), outcome
        verdicts: dict[str, set] = {}
        for b in sorted(self.builds):
            junk = self._junk(b)
            for cid in self.ids(b, "card"):
                verdicts.setdefault(cid, set()).add(cid in junk)
        return frozenset(c for c, v in verdicts.items() if v == {True}), "unknown_build"

    def _junk(self, snapshot_build: str) -> set:
        out = set()
        for cid in self.ids(snapshot_build, "card"):
            p = self.payload(snapshot_build, "card", cid)
            if p["rarity"] in JUNK_RARITY or p["pool"] in JUNK_POOL:
                out.add(cid)
        return out


@functools.lru_cache(maxsize=4)
def default_resolver(root: str = str(gb.ROOT)) -> Resolver:
    return Resolver(Path(root))


def resolve(build, kind: str, item: str, root: Path | None = None) -> Resolution:
    return (Resolver(root) if root else default_resolver()).resolve(build, kind, item)
