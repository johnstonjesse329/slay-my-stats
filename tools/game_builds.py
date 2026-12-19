"""
Game data per build: every run renders with the data of the build it was played on.

The refresh (tools/refresh_game_data.py) used to overwrite card_data.json, the art and the
catalog in place, so a run from an older patch drew today's costs, text and art. Now each refresh
also takes a snapshot of its build:

  game_art/<hash>.<ext>      every served art file, named by a hash of its bytes (card faces, card
                             portraits, relic / potion / enchantment art, their thumbnails). Stored
                             once, never changed, never deleted: a snapshot of any build may point
                             at it. Uploaded with the other art (tools/deploy.py), before any catalog.
  game_builds/<build>.json   that build's versioned catalog (card / relic / potion / enchantment data
                             and the art maps), with art given as /game_art/<hash>.<ext> URLs.

build_site.py publishes each snapshot as catalog-<build>.<hash>.json plus builds.json (the index:
which catalog belongs to which build, and which builds are beta). The latest catalog stays
catalog.json, for the aggregate pages. site/boot.js and js/game-builds.js pick a run's catalog:

  1. the run's own build, exactly;
  2. else the owner-approved mapping for that build (tools/game_builds_policy.json), marked
     "approximate" on the run page;
  3. else the latest catalog, marked approximate (a build with no snapshot and no mapping).

A data-only snapshot (own data, art borrowed) is exact: no tag.

An approximate catalog is for drawing only: nothing that feeds statistics or advice reads it.
`resolve()` below is the same rule in Python; the guard uses it.

    python tools/game_builds.py --snapshot [VERSION]   snapshot the current data (VERSION defaults
                                                       to data_provenance.json's gameVersion)
    python tools/game_builds.py --materialise          make the top-level game data (card_data.json, art, ...)
                                                       the newest NON-beta snapshot again
    python tools/game_builds.py --check                the guard (also run by tools/deploy.py)

The guard WARNS (never fails) about an ingested build with no exact catalog and no approved mapping,
with its run count: the owner leaves such builds alone and their runs are "unknown_build" in analysis.
It fails when an approved mapping points at no snapshot, when a snapshot names an art file that is missing or whose bytes no
longer match its name, or when the build the current data came from (data_provenance.json) has no
snapshot. Ingested builds come from the local run database (tools/run_db.py), or --build.

The top-level game data files and art folders (card_data.json, card_final/, thumbs/, ...) are what
run.py, build_site.py, the Lambda bundles and the run database read as "current". They always equal
the newest NON-beta snapshot (tools/game_builds_policy.json lists the beta builds, ordering is by
version). A refresh on a beta build writes its snapshot and then materialises the top level back from
the newest stable one. Each snapshot therefore holds a "toplevel" section (the data files' exact text and
the art path -> blob map). The guard (--check, tools/deploy.py) fails closed when the top level differs
from that snapshot in any file (missing, different, extra), or when the newest stable snapshot cannot
rebuild it. Taking a build off the beta list promotes it on the next --materialise, but only if its
snapshot is complete; otherwise that fails loudly and nothing is touched.

DATA-ONLY snapshots. A build whose art was never saved (only its card / relic / potion JSON) is a
snapshot marked "art": false, holding "catalog" with cardData, relicData, potionData (no image paths)
and no "toplevel". Analysis reads it like any other (outcome "exact"); the run page draws it with its own
data and the art of the nearest snapshot that has art (publish time, compose_catalog), marked
NOT marked approximate (its data is exact). A data-only snapshot is
never the top level: newest_stable and materialise skip it, and the guard accepts it as long as its data
is complete (data_only_problems). Write one with:  --data-only VERSION --from-data DIR
(a game_data/<version>/ folder of card_data.json, relic_data.json, potion_data.json). Its target and
multiplayerOnly fields, which the JSON lacks, are read from the nearest art snapshot (otherwise identical cards
would count as another version).

The same card / relic ID can mean something else in another build (cost, type, rarity, text). The index
(builds.json) carries "id_changes": per such ID, the build range of each meaning. The guard fails on a
meaning change that no patch-change entry (card_versions.json, run_db `changes`) covers, listing the IDs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ART_DIR = "game_art"
BUILDS_DIR = "game_builds"
POLICY = ROOT / "tools" / "game_builds_policy.json"
ART_URL_PREFIX = f"/{ART_DIR}/"
# Which root each input lives in (tools/test_game_builds.py checks this against `git check-ignore`).
# A deploy reads TRACKED files from the export of the commit and IGNORED data from the main checkout;
# every check takes both roots explicitly and never falls back to ROOT for a tracked file.
TRACKED_INPUTS = ("card_versions.json", "card_versions_changes.json", "tools/game_builds_policy.json",
                  "tools/patch_notes_card_changes.json", "tools/art_manifest.json")
IGNORED_INPUTS = (BUILDS_DIR, ART_DIR, "card_data.json", "relic_data.json", "potion_data.json",
                  "card_variants.json", "data_provenance.json", "local_data/run_db/runs.duckdb")
# The art folders a snapshot covers (the ones that change with the game and name the build's cards,
# relics, potions and enchantments). Icons, node art and encounter art are not versioned.
ART_FOLDERS = ("card_final", "card_portraits", "relic_images", "potion_images", "enchantment_images")
# The catalog fields a snapshot holds (the rest of catalog.json is not game-version data).
FIELDS = ("cardData", "relicData", "potionData", "enchantmentData", "cardVariants", "cardImages",
          "cardImageOverrides", "cardChar", "cardCoop", "cardFinal", "thumbRoots")
# The top-level files every consumer reads as "the current game data" (run.py, build_site.py, the Lambda
# bundles, the run database, the mod pack). A snapshot stores them byte for byte ("toplevel") so the
# top level can always be rebuilt from it: --materialise. data_provenance.json is among them.
TOP_DATA_FILES = ("card_data.json", "relic_data.json", "potion_data.json", "card_variants.json",
                  "enchantments_data.json", "card_game_data.json", "data_provenance.json")
TOP_ART_DIRS = (*ART_FOLDERS, "thumbs")
_BUILD_RX = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")


def build_key(build) -> int | None:
    """'v0.113.1' -> 113001, a number that sorts game versions (same as tools/run_db.py)."""
    m = _BUILD_RX.match(build or "")
    return int(m[1]) * 1_000_000 + int(m[2]) * 1000 + int(m[3]) if m else None


def is_data_only(snap: dict) -> bool:
    """A snapshot of data without art ("art": false): see the module docstring."""
    return snap.get("art") is False


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def art_snapshots(root: Path = ROOT) -> list[str]:
    """Builds whose snapshot has art, oldest first."""
    return [b for b, p in snapshots(root).items() if not is_data_only(_read(p))]


def nearest_art(build: str, root: Path = ROOT) -> str | None:
    """The art-bearing snapshot closest to `build` in version order (the newer one on a tie)."""
    k = build_key(build) or 0
    found = [b for b in art_snapshots(root) if b != build]
    return min(found, key=lambda b: (abs((build_key(b) or 0) - k), -(build_key(b) or 0)), default=None)


def data_only_info(root: Path = ROOT) -> dict:
    """{build: {"artFrom": nearest art build, "artApprox": art could differ}} for every data-only snapshot.
    artApprox is true when a card / relic / potion differs (or is missing on one side) between the snapshot
    and the art build: a changed or new item may have changed art, and the art build has none for a removed one."""
    out = {}
    snaps = snapshots(root)
    for b, p in snaps.items():
        snap = _read(p)
        if not is_data_only(snap):
            continue
        src = nearest_art(b, root)
        approx = True
        if src:
            a = _read(snaps[src])
            mine, theirs = _meanings(snap), _meanings(a, with_target=False)
            mine = {i: {f: v for f, v in m.items() if f != "target"} for i, m in mine.items()}
            theirs = {i: {f: v for f, v in m.items() if f != "target"} for i, m in theirs.items()}
            titles = lambda c: {i: (r.get("title"), r.get("rarity")) for i, r in (c.get("potionData") or {}).items()}
            approx = mine != theirs or titles(snap["catalog"]) != titles(a["catalog"])
        out[b] = {"artFrom": src, "artApprox": approx}
    return out


def load_policy(path: Path = POLICY) -> dict:
    p = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return {"beta": list(p.get("beta") or []), "mappings": dict(p.get("mappings") or {})}


def is_beta(build, policy: dict | None = None) -> bool:
    return build in (policy or load_policy())["beta"]


# ---------------------------------------------------------------------------
# Snapshot
# ---------------------------------------------------------------------------
def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:20]


def blob_name(data: bytes, suffix: str) -> str:
    return f"{_digest(data)}{suffix.lower()}"


class Blobs:
    """Copies art files into game_art/ under the hash of their bytes, once; url() is a url_for maker."""

    def __init__(self, out: Path, root: Path = ROOT):
        self.dir, self.root = out / ART_DIR, root
        self.dir.mkdir(parents=True, exist_ok=True)
        self.by_path: dict[Path, str] = {}
        self.added = 0

    def url(self, path: Path) -> str:
        path = Path(path)
        if path not in self.by_path:
            data = path.read_bytes()
            name = blob_name(data, path.suffix)
            target = self.dir / name
            if not target.exists():
                target.write_bytes(data)
                self.added += 1
            self.by_path[path] = ART_URL_PREFIX + name
        return self.by_path[path]


def _thumb_map(blobs: Blobs, root: Path) -> dict:
    """{"sm": {art url: thumbnail url}, "lg": {...}} for the art the snapshot points at, from the
    thumbs/ bake (tools/bake_thumbs.py). js/item-tips.js thumbSrc() reads it."""
    sm, lg = {}, {}
    arts = root.resolve()
    for path, url in list(blobs.by_path.items()):
        try:
            rel = Path(path).relative_to(arts)
        except ValueError:
            continue
        if rel.parts[0] not in ART_FOLDERS:
            continue
        webp = rel.with_suffix(".webp")
        for table, base in ((sm, root / "thumbs"), (lg, root / "thumbs" / "lg")):
            thumb = base / webp
            if thumb.is_file():
                table[url] = blobs.url(thumb)
    return {"map": {"sm": sm, "lg": lg}}


def snapshot_catalog(blobs: Blobs, root: Path = ROOT) -> dict:
    """The versioned part of catalog.json for the data and art under `root`, art as blob URLs."""
    sys.path.insert(0, str(root))
    import run
    read = lambda p: json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    cards = read(run._CARD_DATA_FILE)
    out = {
        "cardData": cards,
        "relicData": run.resolve_image_paths(read(run._RELIC_DATA_FILE), url_for=blobs.url),
        "potionData": run.resolve_image_paths(read(run._POTION_DATA_FILE), url_for=blobs.url),
        "enchantmentData": run.resolve_image_paths(read(run._ENCHANT_DATA_FILE), url_for=blobs.url),
        "cardVariants": read(run._CARD_VARIANTS_FILE),
        "cardImages": run.build_card_images(url_for=blobs.url),
        "cardImageOverrides": run._PORTRAIT_OVERRIDES,
        "cardChar": run.build_card_char(cards),
        "cardCoop": run.build_card_coop(cards),
        "cardFinal": run.build_card_final_images(url_for=blobs.url),
    }
    out["thumbRoots"] = _thumb_map(blobs, root)
    return out


def snapshot_toplevel(blobs: Blobs, root: Path = ROOT) -> dict:
    """What the top level held for this build: {"text": {data file: its exact text}, "art": {relative
    path: /game_art/<hash> url}} for every TOP_DATA_FILES entry present and every file under TOP_ART_DIRS."""
    text = {n: (root / n).read_bytes().decode("utf-8") for n in TOP_DATA_FILES if (root / n).is_file()}
    art = {}
    for folder in TOP_ART_DIRS:
        base = root / folder
        if base.is_dir():
            for f in sorted(base.rglob("*")):
                if f.is_file():
                    art[f.relative_to(root).as_posix()] = blobs.url(f)
    return {"text": text, "art": art}


def snapshot_build(version: str, root: Path = ROOT, out: Path = ROOT, force: bool = False) -> Path:
    """Write game_builds/<version>.json (and its art blobs) from the data under `root`. A snapshot
    that exists with different content is left alone unless force: a patch that keeps its build
    number is a deliberate re-snapshot, not an accident."""
    if build_key(version) is None:
        raise SystemExit(f"{version!r} is not a game version (v0.115.0).")
    blobs = Blobs(out, root)
    catalog = snapshot_catalog(blobs, root)
    prov = {}
    pf = root / "data_provenance.json"
    if pf.exists():
        d = json.loads(pf.read_text(encoding="utf-8"))
        prov = {k: d.get(k) for k in ("gameVersion", "buildCommit", "buildDate")}
    if prov.get("gameVersion") not in (None, version):
        raise SystemExit(f"The data under {root} was composed from {prov['gameVersion']}, not {version}; "
                         "refusing to file it under the wrong build.")
    body = json.dumps({"build": version, "provenance": prov, "catalog": catalog,
                       "toplevel": snapshot_toplevel(blobs, root)},
                      sort_keys=True, separators=(",", ":"))
    path = out / BUILDS_DIR / f"{version}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_text(encoding="utf-8") != body and not force:
        raise SystemExit(f"{path} already holds different data for {version}; pass --force to replace it.")
    path.write_text(body, encoding="utf-8")
    return path


DATA_ONLY_FILES = (("cardData", "card_data.json"), ("relicData", "relic_data.json"), ("potionData", "potion_data.json"))


def snapshot_data_only(version: str, data_dir: Path, out: Path = ROOT, force: bool = False,
                       source: str | None = None) -> Path:
    """Write game_builds/<version>.json as a DATA-ONLY snapshot ("art": false) from `data_dir`, a folder of
    card_data.json / relic_data.json / potion_data.json (local_data/game_data/<version>/). Image paths are
    dropped: they point at art this build never saved. Nothing is written unless all three files are
    present and non-empty."""
    if build_key(version) is None:
        raise SystemExit(f"{version!r} is not a game version (v0.115.0).")
    data_dir = Path(data_dir)
    cat = {}
    for key, name in DATA_ONLY_FILES:
        f = data_dir / name
        if not f.is_file():
            raise SystemExit(f"{f} is missing: a data-only snapshot needs card, relic and potion data.")
        cat[key] = _read(f)
        if not cat[key]:
            raise SystemExit(f"{f} is empty.")
    for key in ("relicData", "potionData"):
        cat[key] = {i: {k: v for k, v in r.items() if k != "imagePath"} for i, r in cat[key].items()}
    cat["cardChar"] = {i: c["pool"] for i, c in cat["cardData"].items() if "pool" in c}
    cat["cardCoop"] = sorted(i for i, c in cat["cardData"].items() if c.get("multiplayerOnly"))
    body = json.dumps({"build": version, "art": False,
                       "provenance": {"gameVersion": version, "buildCommit": None, "buildDate": None,
                                      "source": source or f"local_data/game_data/{version} (JSON only, no art)"},
                       "catalog": cat}, sort_keys=True, separators=(",", ":"))
    path = out / BUILDS_DIR / f"{version}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_text(encoding="utf-8") != body and not force:
        raise SystemExit(f"{path} already holds different data for {version}; pass --force to replace it.")
    path.write_text(body, encoding="utf-8")
    return path


def data_only_problems(build: str, snap: dict, root: Path = ROOT) -> list[str]:
    """Why a data-only snapshot's data is not complete (empty = it is)."""
    out = []
    cat = snap.get("catalog") or {}
    for key, name in DATA_ONLY_FILES:
        if not cat.get(key):
            out.append(f"{build}: data-only snapshot lacks {key} ({name})")
    if snap.get("build") != build or (snap.get("provenance") or {}).get("gameVersion") != build:
        out.append(f"{build}: data-only snapshot names another build")
    if snap.get("toplevel"):
        out.append(f"{build}: data-only snapshot has a toplevel section (it would look promotable)")
    if art_urls(snap):
        out.append(f"{build}: data-only snapshot names art files")
    if nearest_art(build, root) is None:
        out.append(f"{build}: data-only snapshot has no snapshot with art to borrow art from")
    return out


ART_CATALOG_FIELDS = ("enchantmentData", "cardVariants", "cardImages", "cardImageOverrides", "cardFinal", "thumbRoots")


def compose_catalog(snap: dict, art_snap: dict) -> dict:
    """The catalog a data-only build is published as: its own data, with the art (and the art-side tables)
    of the nearest snapshot that has art. Relic / potion images are matched by ID; an ID the art snapshot
    lacks has none."""
    cat, art = dict(snap["catalog"]), art_snap.get("catalog") or {}
    for key in ART_CATALOG_FIELDS:
        if key in art:
            cat[key] = art[key]
    for key in ("relicData", "potionData"):
        theirs = art.get(key) or {}
        cat[key] = {i: ({**r, "imagePath": theirs[i]["imagePath"]} if i in theirs and "imagePath" in theirs[i] else dict(r))
                    for i, r in (cat.get(key) or {}).items()}
    mp = set(art.get("cardCoop") or ())
    cat["cardCoop"] = sorted(set(cat.get("cardCoop") or ()) | {i for i in cat.get("cardData", {}) if i in mp})
    return cat


# ---------------------------------------------------------------------------
# Index, resolution
# ---------------------------------------------------------------------------
def snapshots(root: Path = ROOT) -> dict[str, Path]:
    """{build: snapshot file}, oldest first."""
    base = root / BUILDS_DIR
    found = {p.stem: p for p in base.glob("v*.json")} if base.is_dir() else {}
    return dict(sorted(found.items(), key=lambda kv: build_key(kv[0]) or 0))


def make_index(builds, policy: dict | None = None, catalogs: dict | None = None,
               changes: dict | None = None, data_only: dict | None = None) -> dict:
    """The index site/boot.js reads (builds.json): {"latest", "first", "builds": {build: {"catalog",
    "beta"}}, "mappings", "id_changes"}. `builds` are the snapshotted builds; `catalogs` maps each to the file it is
    published as (default: the build name). The latest catalog is the newest NON-beta build, so the
    aggregate pages never draw beta data (nor data-only builds, which have no art); a beta build still has
    its own entry. `data_only` ({build: {"artFrom", "artApprox"}}, see data_only_info) adds those fields to
    a data-only build's entry."""
    policy = policy or load_policy()
    data_only = data_only or {}
    ordered = sorted(builds, key=lambda b: build_key(b) or 0)
    steady = [b for b in ordered if b not in policy["beta"] and b not in data_only] or ordered
    return {
        "latest": steady[-1] if steady else None,
        "first": ordered[0] if ordered else None,
        "builds": {b: {"catalog": (catalogs or {}).get(b, b), "beta": b in policy["beta"], **data_only.get(b, {})}
                   for b in ordered},
        "mappings": {k: v for k, v in policy["mappings"].items() if v in ordered},
        "id_changes": changes or {},
    }


# ---------------------------------------------------------------------------
# Same ID, different meaning across builds
# ---------------------------------------------------------------------------
# What makes a card / relic "the same thing": a change in any of these is a change of meaning.
CARD_MEANING = ("type", "rarity", "energy", "stars", "costsX", "starsX", "pool", "desc", "descUpgraded",
                "keywords", "keywordsUpgraded", "vars", "varsUpgraded", "target")
RELIC_MEANING = ("rarity", "desc", "vars")


def card_targets(snap: dict) -> dict:
    """{card id: target fields} from a snapshot's raw game data ({} for a data-only snapshot)."""
    targets = {}
    try:
        for c in json.loads(snap["toplevel"]["text"]["card_game_data.json"]).get("Cards", []):
            t = {k: v for k, v in c.items() if "target" in k.lower()}
            if t and c.get("Entry"):
                targets["CARD." + c["Entry"]] = t
    except (KeyError, ValueError, TypeError):
        pass
    return targets


def _meanings(snap: dict, ref: dict | None = None, with_target: bool = True) -> dict:
    """{id: {field: value}} for every card and relic of one snapshot (target comes from the raw game data;
    a data-only snapshot has none, so `ref`, the nearest art snapshot, lends its targets)."""
    cat, out = snap.get("catalog", {}), {}
    targets = card_targets(snap) if with_target else {}
    if not targets and ref is not None and with_target:
        targets = card_targets(ref)
    for cid, c in (cat.get("cardData") or {}).items():
        m = {f: c.get(f) for f in CARD_MEANING if f != "target"}
        if cid in targets:
            m["target"] = targets[cid]
        out[cid] = m
    for rid, r in (cat.get("relicData") or {}).items():
        out[rid] = {f: r.get(f) for f in RELIC_MEANING}
    return out


def snapshot_meanings(build: str, root: Path = ROOT) -> dict:
    """{id: meaning} for one snapshot; a data-only one borrows targets from the nearest art snapshot."""
    snap = json.loads(snapshots(root)[build].read_text(encoding="utf-8"))
    if is_data_only(snap):
        src = nearest_art(build, root)
        return _meanings(snap, _read(snapshots(root)[src]) if src else None)
    return _meanings(snap)


def id_changes(root: Path = ROOT, only: set | None = None) -> dict:
    """{id: [{"from": build, "to": build, "changed": [fields that differ from the range before]}]}: for every
    card / relic whose meaning differs between snapshots, the build range of each meaning (oldest first).
    IDs that mean the same in every snapshot that holds them are left out. A build that lacks the ID ends
    its range; a later return starts a new one."""
    ranges: dict = {}
    last: dict = {}
    for build, path in snapshots(root).items():
        if only is not None and build not in only:
            continue
        now = snapshot_meanings(build, root)
        for i, m in now.items():
            rs = ranges.setdefault(i, [])
            if rs and rs[-1]["to"] == last.get(i) and rs[-1]["_m"] == m:
                rs[-1]["to"] = build
            else:
                prev = rs[-1]["_m"] if rs else None
                diff = ([] if prev is None else [f for f in sorted(m.keys() | prev.keys()) if m.get(f) != prev.get(f)])
                rs.append({"from": build, "to": build, "changed": diff, "_m": m})
            last[i] = build
        for i in ranges:   # an ID this build lacks: close its range
            if i not in now:
                last[i] = None
    return {i: [{k: v for k, v in r.items() if k != "_m"} for r in rs]
            for i, rs in ranges.items() if len(rs) > 1}


def _covered(i: str, prev: str, new: str, tracked: Path, notes: list | None, titles: dict) -> bool:
    """True when the patch-change data names this ID between snapshots `prev` and `new`: card_versions.json
    (the build each card was last reworked, any build after `prev` counts) or a run_db `changes` row
    (`notes`: [(build_key, card id or None, lower-case name)])."""
    lo, hi = build_key(prev) or 0, build_key(new) or 0
    vf = tracked / "card_versions.json"   # tracked: read from the commit, never from the data root
    if vf.is_file():
        v = build_key(json.loads(vf.read_text(encoding="utf-8")).get(i))
        if v is not None and v > lo:
            return True
    for key, card, name in notes or []:
        if lo < (key or 0) <= hi and (card == i or (name and name == titles.get(i))):
            return True
    return False


def uncovered_id_changes(root: Path, *, tracked: Path, notes: list | None = None) -> dict:
    """{id: [(prev build, new build, changed fields)]} for meaning changes the patch-change data does not
    cover (the same ID, different meaning, nobody wrote it down: a card whose old runs would silently
    read as the new card)."""
    changes, out = id_changes(root), {}
    if not changes:
        return out
    titles = {}
    for snap_path in list(snapshots(root).values())[-1:]:
        cat = json.loads(snap_path.read_text(encoding="utf-8")).get("catalog", {})
        for d in (cat.get("cardData") or {}, cat.get("relicData") or {}):
            titles.update({i: (x.get("title") or "").lower() for i, x in d.items()})
    for i, rs in changes.items():
        for a, b in zip(rs, rs[1:]):
            if not b["changed"]:
                continue
            if not _covered(i, a["to"], b["from"], tracked, notes, titles):
                out.setdefault(i, []).append((a["to"], b["from"], b["changed"]))
    return out


def change_notes(run_db: Path | None = None) -> list | None:
    """The run database's patch-note `changes` rows as [(build_key, card id, lower-case name)], or None."""
    if run_db is None:
        sys.path.insert(0, str(ROOT / "tools"))
        from worktree_setup import main_checkout
        run_db = main_checkout(ROOT) / "local_data" / "run_db" / "runs.duckdb"
    if not run_db.exists():
        return None
    import duckdb
    con = duckdb.connect(str(run_db), read_only=True)
    try:
        return [(k, c, (n or "").lower()) for k, c, n in
                con.execute("SELECT build_key, card, name FROM changes").fetchall()]
    except duckdb.Error:
        return None
    finally:
        con.close()



def resolve(index: dict, build) -> tuple[str | None, bool]:
    """(snapshot build to draw `build`'s run with, approximate?). Exact; else the approved mapping;
    else the latest (a build older than the first snapshot, or one nobody approved yet: the guard
    refuses to ship the second case, the page still draws). (None, True) when there are no snapshots."""
    if build in index["builds"]:
        return build, False   # data-only builds borrow art but show no tag: their data is exact
    mapped = index["mappings"].get(build)
    if mapped in index["builds"]:
        return mapped, True
    return index["latest"], True


# ---------------------------------------------------------------------------
# The top level = the newest stable snapshot
# ---------------------------------------------------------------------------
class IncompleteSnapshot(SystemExit):
    pass


def newest_stable(root: Path, policy: dict) -> str | None:
    """The newest snapshotted build that is not on the beta list (version order, not file date).
    `policy` is loaded by the caller from the tracked tools/game_builds_policy.json."""
    stable = [b for b in art_snapshots(root) if b not in policy["beta"]]
    return stable[-1] if stable else None


def _sha(data: bytes) -> str:
    return _digest(data)


def expected_manifest(build: str, root: Path = ROOT) -> tuple[dict, dict]:
    """(manifest {relative path: hash}, source {relative path: ("text", str) | ("art", blob name)}) of
    what the top level must hold for `build`. Raises IncompleteSnapshot when the snapshot cannot rebuild
    it: no "toplevel" section, a required data file missing, a blob missing or altered, or a snapshot
    that names another build."""
    path = snapshots(root).get(build)
    if path is None:
        raise IncompleteSnapshot(f"{build} has no snapshot (game_builds/{build}.json).")
    snap = json.loads(path.read_text(encoding="utf-8"))
    if is_data_only(snap):
        raise IncompleteSnapshot(f"game_builds/{build}.json is a data-only snapshot (no art): it can never be the top level.")
    top = snap.get("toplevel")
    if not top:
        raise IncompleteSnapshot(f"game_builds/{build}.json has no toplevel section (made before snapshots "
                                 f"could rebuild the top level): re-snapshot it from {build}'s own data.")
    missing = [n for n in ("card_data.json", "relic_data.json", "potion_data.json", "data_provenance.json")
               if n not in top["text"]]
    if missing:
        raise IncompleteSnapshot(f"game_builds/{build}.json lacks {', '.join(missing)}.")
    version = json.loads(top["text"]["data_provenance.json"]).get("gameVersion")
    if version != build or snap.get("build") != build:
        raise IncompleteSnapshot(f"game_builds/{build}.json holds data of {version}, not {build}.")
    manifest, source = {}, {}
    for name, text in top["text"].items():
        manifest[name], source[name] = _sha(text.encode("utf-8")), ("text", text)
    for rel, url in top["art"].items():
        name = url[len(ART_URL_PREFIX):]
        blob = root / ART_DIR / name
        if not blob.is_file():
            raise IncompleteSnapshot(f"{build}: art blob {url} (for {rel}) is missing from {ART_DIR}/.")
        manifest[rel], source[rel] = Path(name).stem, ("art", name)
    return manifest, source


def disk_manifest(root: Path = ROOT) -> dict:
    """{relative path: hash} of the top-level data files and everything under TOP_ART_DIRS."""
    out = {n: _sha((root / n).read_bytes()) for n in TOP_DATA_FILES if (root / n).is_file()}
    for folder in TOP_ART_DIRS:
        base = root / folder
        if base.is_dir():
            for f in base.rglob("*"):
                if f.is_file():
                    out[f.relative_to(root).as_posix()] = _sha(f.read_bytes())
    return out


def manifest_problems(root: Path, policy: dict) -> list[str]:
    """Where the top level differs from what materialising the newest stable snapshot gives: missing,
    different and extra files, one line each (capped). Fail-closed: no stable snapshot is a problem."""
    build = newest_stable(root, policy)
    if build is None:
        return ["no stable (non-beta) game-data snapshot: the top-level game data has no source"]
    try:
        want, _ = expected_manifest(build, root)
    except IncompleteSnapshot as e:
        return [f"newest stable build {build}: {e}"]
    have = disk_manifest(root)
    diff = ([f"missing: {k}" for k in sorted(want.keys() - have.keys())]
            + [f"different: {k}" for k in sorted(k for k in want.keys() & have.keys() if want[k] != have[k])]
            + [f"not in {build}'s snapshot: {k}" for k in sorted(have.keys() - want.keys())])
    if not diff:
        return []
    shown = diff[:8] + ([f"... and {len(diff) - 8} more"] if len(diff) > 8 else [])
    return [f"the top-level game data is not {build} (the newest stable build): {len(diff)} file(s) differ; "
            "run python tools/game_builds.py --materialise"] + ["  " + d for d in shown]


def materialise(root: Path, policy: dict, build: str | None = None) -> tuple[str, int, int]:
    """Make the top level exactly the newest stable snapshot (or `build`, which must not be beta):
    write what is missing or different, delete extra files under the art folders and the stale data
    files, then re-record the art manifest. Returns (build, written, removed). An incomplete or missing
    snapshot raises before anything is touched."""
    build = build or newest_stable(root, policy)
    if build is None:
        raise IncompleteSnapshot("no stable (non-beta) snapshot to materialise.")
    if build in policy["beta"]:
        raise IncompleteSnapshot(f"{build} is on the beta list; the top level is only ever a stable build.")
    want, source = expected_manifest(build, root)
    have = disk_manifest(root)
    written = removed = 0
    for rel, h in want.items():
        if have.get(rel) == h:
            continue
        kind, val = source[rel]
        dst = root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if kind == "text":
            dst.write_bytes(val.encode("utf-8"))
        else:
            shutil.copyfile(root / ART_DIR / val, dst)
        written += 1
    for rel in sorted(have.keys() - want.keys()):
        (root / rel).unlink()
        removed += 1
    left = manifest_problems(root, policy)
    if left:
        raise IncompleteSnapshot("materialise did not converge:\n  " + "\n  ".join(left))
    if root == ROOT:
        import art_manifest
        art_manifest.update([d for d in TOP_ART_DIRS], root)
    return build, written, removed


# ---------------------------------------------------------------------------
# Guard
# ---------------------------------------------------------------------------
def art_urls(node) -> set[str]:
    out = set()
    if isinstance(node, str):
        if node.startswith(ART_URL_PREFIX):
            out.add(node)
    elif isinstance(node, dict):
        for k, v in node.items():
            out |= art_urls(k) | art_urls(v)
    elif isinstance(node, list):
        for v in node:
            out |= art_urls(v)
    return out


def ingested_builds(run_db: Path | None = None) -> dict[str, int] | None:
    """{build: run count} of the runs in the local run database (the repo folder's, from a worktree), or
    None when there is no database."""
    if run_db is None:
        sys.path.insert(0, str(ROOT / "tools"))
        from worktree_setup import main_checkout
        run_db = main_checkout(ROOT) / "local_data" / "run_db" / "runs.duckdb"
    if not run_db.exists():
        return None
    import duckdb
    con = duckdb.connect(str(run_db), read_only=True)
    try:
        return {b: n for b, n in con.execute("SELECT build, count(*) FROM runs GROUP BY build").fetchall() if b}
    finally:
        con.close()


def problems(ingested, root: Path, policy: dict, *, tracked: Path, top_level: bool = True,
             notes: list | None = None, warnings: list | None = None, news: list | None = None) -> list[str]:
    """Everything the guard fails on, one line each. `ingested`: builds of the runs the site holds
    (None = unknown, itself a problem). An uncovered ID meaning change fails only when the newer build is
    stable; when it is a beta build the line goes to `warnings` instead (the patch notes may not exist yet).
    card_versions.json is built from these snapshots (tools/build_card_versions.py), so a meaning change
    is covered by construction; the guard instead fails when that file is stale (`news`: the Steam news
    items, to compare the notes half too).
    Two roots, never mixed: `root` holds the IGNORED data (game_builds/, game_art/, the top-level data
    files, data_provenance.json); `tracked` holds the TRACKED files (card_versions.json,
    card_versions_changes.json), which a deploy reads from the export of the commit, not from `root`.
    `policy` is loaded by the caller from the tracked tools/game_builds_policy.json."""
    snaps = snapshots(root)
    index = make_index(snaps, policy, data_only=data_only_info(root))
    out = []
    unmatched: list[str] = []
    if ingested is None:
        out.append("cannot list the ingested builds: no local run database (build it with tools/run_db.py, "
                   "or pass --build for each)")
    else:
        for b in sorted(ingested, key=lambda x: (build_key(x) or 0, x)):
            k = build_key(b)
            if b in snaps or (policy["mappings"].get(b) in snaps):
                continue
            if b in policy["mappings"]:
                out.append(f"{b}: approved mapping -> {policy['mappings'][b]}, which has no snapshot")
            else:
                unmatched.append(b)   # no snapshot, no mapping: left alone on purpose (owner), warned below
        if unmatched and warnings is not None:
            counts = ingested if isinstance(ingested, dict) else {}
            warnings.append("unmatched builds (runs but no game data and no mapping; per-run analysis counts them "
                            "as unknown_build): " + ", ".join(
                                f"{b} ({counts[b]} runs)" if b in counts else b for b in unmatched))
    for target in policy["mappings"].values():
        if target not in snaps:
            out.append(f"mapping target {target} has no snapshot")
    art = root / ART_DIR
    for b, path in snaps.items():
        try:
            urls = art_urls(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError) as e:
            out.append(f"{b}: snapshot unreadable ({e})")
            continue
        if is_data_only(_read(path)):
            out += data_only_problems(b, _read(path), root)
        for url in sorted(urls):
            f = art / url[len(ART_URL_PREFIX):]
            if not f.is_file():
                out.append(f"{b}: art file {url} is missing")
            elif f.stem != _digest(f.read_bytes()):
                out.append(f"{b}: art file {url} does not match its name (changed after it was stored)")
    prov = root / "data_provenance.json"
    if prov.exists():
        version = json.loads(prov.read_text(encoding="utf-8")).get("gameVersion")
        if version and version not in snaps:
            out.append(f"the current game data came from {version} (data_provenance.json) but game_builds/"
                       f"{version}.json does not exist: python tools/game_builds.py --snapshot")
    else:
        out.append("data_provenance.json is missing: cannot tell which build the current data is")
    if top_level:
        out += manifest_problems(root, policy)
    for i, rows in sorted(uncovered_id_changes(root, tracked=tracked, notes=notes).items()):
        for a, b, fields in rows:
            line = (f"{i} changed meaning between {a} and {b} ({', '.join(fields)}) and no patch-change entry "
                    "(card_versions.json / run_db changes) covers it: older runs would read it as the new one")
            if b in policy["beta"]:
                if warnings is not None:
                    warnings.append(line + " (beta build: warning only)")
            else:
                out.append(line)
    import build_card_versions
    out += build_card_versions.stale_problems(root, news, tracked=tracked, policy=policy)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--snapshot", nargs="?", const="", metavar="VERSION")
    ap.add_argument("--force", action="store_true", help="with --snapshot: replace a different snapshot")
    ap.add_argument("--from-root", metavar="DIR", help="with --snapshot: read the data and art from DIR "
                    "(a checkout whose top level holds that build) instead of this one")
    ap.add_argument("--data-only", metavar="VERSION", help="write a data-only snapshot (no art) of VERSION "
                    "from --from-data")
    ap.add_argument("--from-data", metavar="DIR", help="with --data-only: the game_data/<version> folder")
    ap.add_argument("--out", metavar="DIR", help="with --data-only: write DIR/game_builds/<v>.json instead of "
                    "this checkout's game_builds/ (a scratch run)")
    ap.add_argument("--materialise", action="store_true", help="rebuild the top-level game data from the "
                    "newest stable (non-beta) snapshot")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--build", action="append", default=[], help="with --check: an ingested build to require "
                    "(instead of reading the run database)")
    args = ap.parse_args(argv)
    if args.snapshot is not None:
        version = args.snapshot
        if not version:
            pf = ROOT / "data_provenance.json"
            version = json.loads(pf.read_text(encoding="utf-8")).get("gameVersion") if pf.exists() else None
            if not version:
                raise SystemExit("data_provenance.json names no gameVersion; pass the version.")
        path = snapshot_build(version, root=Path(args.from_root) if args.from_root else ROOT, force=args.force)
        print(f"snapshot -> {path}")
        return 0
    if args.data_only:
        if not args.from_data:
            raise SystemExit("--data-only needs --from-data DIR.")
        print(f"data-only snapshot -> {snapshot_data_only(args.data_only, Path(args.from_data), out=Path(args.out) if args.out else ROOT, force=args.force)}")
        return 0
    if args.materialise:
        build, written, removed = materialise(ROOT, load_policy(ROOT / "tools" / "game_builds_policy.json"))
        print(f"top level = {build}: {written} file(s) written, {removed} removed")
        return 0
    if args.check:
        warned: list[str] = []
        import build_card_versions
        found = problems(set(args.build) if args.build else ingested_builds(), ROOT,
                         load_policy(ROOT / "tools" / "game_builds_policy.json"), tracked=ROOT,
                         notes=change_notes(), warnings=warned,
                         news=build_card_versions.load_news(build_card_versions.DEFAULT_NOTES))
        for w in warned:
            print("  warning:", w)
        for p in found:
            print("  !", p)
        print("game builds: " + (f"{len(found)} problem(s)" if found else "ok"))
        return 1 if found else 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
