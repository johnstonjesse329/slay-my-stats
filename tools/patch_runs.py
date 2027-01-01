"""
tools/patch_runs.py -- change listed stored run records in place, without a rebuild.

    python tools/patch_runs.py seed-baseline --data F --compare old.json --parser N --baseline base.json
    python tools/patch_runs.py plan   --data F --from ops.json [--compare new.json] --stage S --old-parser N
                                      --baseline base.json --manifest m.json
    python tools/patch_runs.py apply  --data F --stage S --manifest m.json --journal DIR
    python tools/patch_runs.py verify --data F --manifest m.json
    python tools/patch_runs.py stamp  --data F --stage S --manifest m.json --journal DIR
    python tools/patch_runs.py undo   --data F --stage S --manifest m.json --journal DIR

Corrects stored runs for a parser change from a tools/compare_runs.py --out list, and removes runs or sets
fields from a reviewed list, writing telemetry/ where needed. FULL_VERSION = False refuses all but the
compare list (_version_one).

F is a folder copy of the data store; --bucket NAME instead of --data works on S3 (reads go through
tools/blob_cache.py; apply, stamp and undo then also need --confirm-write). An object the synced copy of the
bucket (smst-s3-cache/<stage> beside the repo folder, or SMST_S3_CACHE) holds at the listed ETag is read from
there and not downloaded. ops.json is the --out of
tools/compare_runs.py; then --compare is not needed. The full version also takes a reviewed list of
{"slug", "ts", "set": {...}} / {"slug", "ts", "remove": true}, each with an optional "old_hash" and "unset":
[fields to drop], and then --compare gives the comparison. The tool never picks runs. A listed record the raw
uploads alone do not give (figures a later copy wiped) is accepted when the replay that also reads that run's
stored log gives it.

{"slug", "ts", "exclude": "<reason>"} in the list accounts for a run the comparison lists as different but that
must not change: plan records and prints the reason, apply leaves the record alone, and verify fails unless it
is as plan saw it. It needs --compare.

plan writes only the manifest. It takes "no other run differs" from the comparison, and refuses when the
code or game data differs from what was compared, a compared upload is gone, or a stored record changed
with no new upload. It replays only the raw uploads that name the listed runs or arrived since the
comparison, and refuses unless every new record equals that rebuild. --baseline lists the raw upload
hashes for which a clean comparison showed stored record == old parser, and the start times in each; a
patched player's upload that is not in it is reported, never assumed clean. The manifest holds the hash
of every object and the content every written object must end with.

apply changes month records (old hash -> new, anything else stops), then recomputes the patched
players' summary, list entry, seeds and co-op files, then the site totals by a full recount. Running it
again finishes an interrupted run and changes nothing twice. verify checks every object against the
manifest, the patched runs against a replay of their uploads and the totals against a recount. What players
uploaded after plan is re-checked instead of failed: a listed run must still hold the patched record, any
other changed or new record must equal a replay of the player's uploads or the new upload's own parse, and
derived files and totals a recompute. stamp
verifies, moves every profile's parser stamp and then writes the rebuild marker. undo restores only
records that still equal the patched ones and that the journal shows this manifest changed. Every write is
conditional, and --journal keeps each object's first original. On a bucket only the run data folders are
hashed (the others are live counters).

A listed run whose raw uploads hold a fuller event log than telemetry/ gets that log written too. A
removal adds the held IDs to the player's "built" stamp, as a rebuild would. --bucket must be the stage's
data bucket, and apply, verify, stamp and undo take only the destination planned; apply, verify and stamp
also need the code and game data planned. On a bucket with a parser change, stamp refuses unless the
deploy's rebuild marker shows this code deployed (patch_owed, or rolled_back with the same inputs), and
writes the clean marker when no profile is left. undo after that marks it owed again, and with the same
--journal puts back every profile's parser and "built" stamp and the known-ID table that stamp moved,
each only where it still holds what stamp wrote.

The nightly job's files are not patched. apply and verify fail when one still lists a removed run, and
name each one built before the apply as stale until that job runs.

Exit 0: done or clean. 1: refused, stopped or differences found. 2: could not run.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import sys
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(_ROOT / "tools"), str(_ROOT / "infra" / "lambda" / "ingest"), str(_ROOT)]

import blob_cache  # noqa: E402
import compare_runs  # noqa: E402
import cpu_affinity  # noqa: E402
import handler  # noqa: E402
import rebuild_profiles  # noqa: E402
import rebuild_scope  # noqa: E402
import shared_dir_store  # noqa: E402
import worktree_setup  # noqa: E402

FULL_VERSION = True  # False refuses everything but a compare list; see _version_one
TRIES = 5
TOTALS = (handler.STATS_KEY, handler.ACTS_KEY)
BUCKET_DATA = ("users/", "raw/", "ids/", "coop/", "telemetry/")
# Written by the nightly job and by upload results that expire; the patch writes none of them.
NOT_OURS = ("users/_uploads/", "users/_fight-demand.json.gz", "users/_showcase.json.gz",
            "users/_op-runs.json.gz", "users/_hall.json.gz", "users/_versions.json.gz")
# What the nightly job builds from the runs; after a patch each is old until that job runs again.
NIGHTLY = ("users/_showcase.json.gz", "users/_op-runs.json.gz", "users/_hall.json.gz",
           "users/_fight-demand.json.gz", "mod/v1/pack.json.gz")


class Stop(Exception):
    """Refused or stopped; the message names slugs and start times only."""


record_hash = compare_runs.record_hash


def _version_one(entries, from_compare: bool) -> None:
    """Refuses what this version leaves out, in listed items (plan) or manifest ops."""
    if not FULL_VERSION and (not from_compare or any(
            e.get("remove") or e.get("new", 0) is None or {"set", "unset", "log"} & e.keys() for e in entries)):
        raise Stop("removals, set/unset run lists and telemetry writes are not in this version")


def _digest(ops) -> str:
    return hashlib.sha256(json.dumps(ops, sort_keys=True).encode()).hexdigest()


def _doc(store, key):
    got = store.get(key)
    return handler._unpack(got[0]) if got else None


def _journal(store, journal, key) -> None:
    """The object as it was before this tool first wrote it."""
    if journal is None:
        return
    path = Path(journal) / key
    got = store.get(key)
    if got is None or path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_bytes(got[0])
    part.replace(path)


class _Tracked(compare_runs.Overlay):
    """An in-memory overlay that remembers each key's ETag as first read, so the commit is conditional."""

    def __init__(self, base):
        super().__init__(base)
        self.seen = {}

    def _note(self, key):
        if key not in self.seen:
            self.seen[key] = self.base.etag(key)

    def get(self, key):
        if key in self.written or key in self.gone:
            return super().get(key)
        got = super().get(key)
        self.seen.setdefault(key, got[2] if got else None)  # of what was read: no second request
        return got

    def etag(self, key):
        self._note(key)
        return super().etag(key)


def _changes(store, work) -> tuple[_Tracked, list]:
    """(overlay after work(overlay), keys whose content would differ from the store)."""
    _scope(store)  # listings no older than what work reads first
    over = _Tracked(store)
    with contextlib.redirect_stdout(io.StringIO()):
        work(over)
    keys = [k for k, v in over.written.items() if _doc(store, k) != handler._unpack(v[0])]
    return over, keys + [k for k in over.gone if store.get(k) is not None]


def _commit(store, journal, work, only=None) -> None:
    """Run a handler function in memory, then write what it changed. A conflict computes it all again."""
    for _ in range(TRIES):
        try:
            over, keys = _changes(store, work)
            for key in keys:
                if only is not None and key not in only:
                    continue
                _journal(store, journal, key)
                if key in over.gone:
                    store.delete(key, over.seen.get(key))
                else:
                    data, _, _, meta = over.written[key]
                    store.put(key, data, meta, over.seen.get(key))
            return
        except handler.StoreConflict:
            continue
    raise Stop("the store kept changing under a derived file; run it again")


def _live(runs, op):
    found = [r for r in runs if r["ts"] == op["ts"]]
    if len(found) > 1:
        raise Stop(f"{op['slug']} {op['ts']}: more than one stored record")
    return found[0] if found else None


def _month_runs(store, slug, month) -> list:
    doc = _doc(store, handler.month_key(slug, month))
    return doc["runs"] if doc else []


def _by_month(ops) -> dict:
    out = {}
    for op in ops:
        out.setdefault((op["slug"], handler.month_of(op["ts"])), []).append(op)
    return out


def _made_path(journal, manifest_id) -> Path:
    return Path(journal) / f"made-{manifest_id}.json"


def _made(path) -> set:
    """{(kind, slug, ts)} this manifest changed, as the journal has it."""
    return {tuple(x) for x in json.loads(path.read_text(encoding="utf-8"))} if path and path.exists() else set()


def _mark(path, add=(), drop=()) -> set:
    """Add and drop marks; returns what was newly added. Marked before the write, dropped if it loses."""
    if path is None:
        return set()
    have = _made(path)
    new = set(add) - have
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(sorted((have | new) - set(drop))), encoding="utf-8")
    part.replace(path)
    return new


def _stamped_path(journal, manifest_id) -> Path:
    return Path(journal) / f"stamped-{manifest_id}.json"


def _stamped(path) -> dict:
    """{"profiles": {slug: {field: [before, written]}}, "table": [before, written]} of this manifest's stamp."""
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"profiles": {}}


def _note_stamp(path, doc) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(doc), encoding="utf-8")
    part.replace(path)


def _events(log) -> int:
    return len(log.get("log") or []) if isinstance(log, dict) else -1


def _write_log(store, journal, made, op, steam_id, undo) -> bool:
    """Put the fuller log under telemetry/ (never over one as full), or take it back. False: left alone."""
    key, mark = handler.telemetry_key(steam_id, op["ts"]), ("log", op["slug"], op["ts"])
    for _ in range(TRIES):
        got = store.get(key)
        have = handler._unpack(got[0]) if got else None
        if not undo and have is not None and _events(have) >= _events(op["log"]):
            return True
        if undo and have == op["log_old"]:
            return True
        if undo and have != op["log"]:
            return False
        target = op["log_old"] if undo else op["log"]
        _journal(store, journal, key)
        new = _mark(made, add=[mark])
        try:
            if target is None:
                store.delete(key, got[2])
            else:
                store.put(key, handler._pack(target), {}, got[2] if got else None)
            return True
        except handler.StoreConflict:
            _mark(made, drop=new)
    raise Stop(f"{op['slug']} {op['ts']}: the log kept changing; run it again")


def _write_month(store, journal, slug, month, ops, undo, made=None) -> list:
    """Move each op's record to its target, where it is at the other end. Returns the ops left alone."""
    key = handler.month_key(slug, month)
    for _ in range(TRIES):
        got = store.get(key)
        runs = handler._unpack(got[0])["runs"] if got else []
        new, left, moving = list(runs), [], []
        for op in ops:
            have = record_hash(_live(runs, op))
            source, target = ("new", "old") if undo else ("old", "new")
            if have == op[f"{target}_hash"]:
                continue
            if have != op[f"{source}_hash"]:
                left.append(op)
                continue
            moving.append(("run", slug, op["ts"]))
            new = [r for r in new if r["ts"] != op["ts"]]
            if op[target] is not None:
                new.append(op[target])
        if left and not undo:
            raise Stop("; ".join(f"{o['slug']} {o['ts']}: the stored record is neither old nor new" for o in left))
        if new == runs:
            return left
        new.sort(key=lambda r: r["ts"])
        _journal(store, journal, key)
        marked = _mark(made, add=moving) if not undo else set()
        try:
            if new:
                store.put(key, handler._pack({"v": 2, "runs": new}), got[3] if got else {}, got[2] if got else None)
            else:
                store.delete(key, got[2])
            return left
        except handler.StoreConflict:
            _mark(made, drop=marked)
            continue
    raise Stop(f"{slug} {month}: the month file kept changing; run it again")


def _excluded(record) -> bool:
    """Left out of site-wide figures (run.run_excluded where the code has it)."""
    return getattr(handler.run, "run_excluded", handler.run.run_is_assisted)(record)


def _listed(data: bytes) -> dict:
    """{slug: "updated"} of a player list."""
    return {p["slug"]: p["updated"] for p in handler._unpack(data)["players"] if "updated" in p}


def _times(store, slugs, known=None, journal=None) -> dict:
    """{slug: the list "updated" to give a player the patch has to list again}. A patch is not an upload: it is
    the newest of what the list holds, held at plan time (`known`) or held when first written (`journal`);
    a player never listed gets their newest raw upload's time."""
    got = store.get(handler.INDEX_KEY)
    found = [known or {}, _listed(got[0]) if got else {}]
    path = Path(journal) / handler.INDEX_KEY if journal else None
    if path and path.exists():
        found.append(_listed(path.read_bytes()))
    out = {s: max(f[s] for f in found if s in f) for s in slugs if any(s in f for f in found)}
    players = {slug: sid for sid, slug in rebuild_profiles._players(store).items()}
    for slug in set(slugs) - out.keys():
        out[slug] = max((when for _, when in store.list_modified(f"raw/{players.get(slug)}/")), default=0)
    return out


def _derive_player(store, slug, ops, when, held=(), restore=None) -> None:
    """Summary, list entry and seed file of one player from their stored months."""
    got = store.get(handler.blob_key(slug))
    doc = handler._unpack(got[0])
    months, tally, every = {}, {}, []
    for m in sorted(set(doc.get("months", {})) | {handler.month_of(o["ts"]) for o in ops}):
        runs = _month_runs(store, slug, m)
        if runs:
            months[m] = [r["ts"] for r in runs]
            tally[m] = handler.month_tally(runs)
            every += runs
    built = doc.get("built")
    if isinstance(built, dict) and any("offgame" in (o[side] or {}) for o in ops for side in ("old", "new")):
        found = sorted({i for r in every for i in r.get("offgame") or ()})  # as a rebuild stamps it
        built = {k: v for k, v in built.items() if k != "offgame"} | ({"offgame": found} if found else {})
    if held:
        built = handler._merge_built(built, {"ids": held})
    if isinstance(built, dict) and isinstance(restore, dict):
        built = {**built, "held": restore.get("held", []), "capped": restore.get("capped", False)}
    new = handler._summary(doc["name"], months, doc.get("noRaw", []), doc.get("parser", 0), tally, built)
    if new != doc:
        store.put(handler.blob_key(slug), handler._pack(new), got[3], got[2])
    handler._update_index(store, slug, doc["name"], len(every), when, handler.run_totals(tally.values()),
                          keep_updated=True)
    seeds = store.get(handler.seeds_key(slug))
    entries = handler.merge_seeds([], handler.seed_entries(every))
    if seeds or entries:
        store.put(handler.seeds_key(slug), handler._pack({"v": 1, "runs": entries}), {}, seeds[2] if seeds else None)


def _refresh_partners(store, slug, entries) -> None:
    """The links of everyone who shared a game with these removed entries. The co-op update finds them
    through the entry in coop/, which is already gone when an earlier, partial attempt removed it."""
    for e in entries:
        listed = (_doc(store, handler.coop_key(e["seed"])) or {}).get("runs", [])
        for other in sorted({r["slug"] for r in listed
                             if r["slug"] != slug and handler.coop_bucket(r) == handler.coop_bucket(e)}):
            handler._refresh_links(store, other, {e["seed"]: set()})


def _derive(store, ops, times, undo=None, restore=None) -> None:
    """`undo`: the (slug, ts) being taken back, None on an apply. `restore`: {slug: "built" to go back to}."""
    for slug in sorted({o["slug"] for o in ops}):
        mine = [o for o in ops if o["slug"] == slug]
        add, drop, gone, held = [], [], [], set()
        for op in mine:
            live = record_hash(_live(_month_runs(store, slug, handler.month_of(op["ts"])), op))
            if undo is None and op["new"] is None and live is None:
                held.update(op.get("held", ()))
            if not op.get("coop"):
                continue
            if undo is not None and (slug, op["ts"]) in undo and live == op["old_hash"]:
                add += op["coop"]
            elif undo is None and live == op["new_hash"]:
                drop += [(e["seed"], e["ts"]) for e in op["coop"]]
                gone += op["coop"]
        _derive_player(store, slug, mine, times[slug], sorted(held), (restore or {}).get(slug))
        if add or drop:
            handler._update_coop(store, slug, add, drop)
            _refresh_partners(store, slug, gone)


def _recount(store) -> None:
    # Only players in the list, and only the months their summaries name.
    handler.recount_stats(store, workers=1)


def _manifest_digest(manifest) -> str:
    return _digest({k: v for k, v in manifest.items() if k != "id"})


def _check_manifest(manifest, store, code=True) -> list:
    if _manifest_digest(manifest) != manifest["id"]:
        raise Stop("the manifest does not match its digest")
    _version_one(manifest["ops"], manifest.get("from_compare", False))
    if manifest["destination"] != getattr(store, "_bucket", None):
        raise Stop("the manifest was planned for another destination")
    if code and manifest["code"] != compare_runs.code_digest():
        raise Stop("the code or game data differs from what was planned")
    return manifest["ops"]


def _apply(store, ops, journal, updated=None, made=None) -> None:
    groups = _by_month(ops)
    for (slug, month), group in groups.items():  # every record is looked at before anything is written
        runs = _month_runs(store, slug, month)
        for op in group:
            if record_hash(_live(runs, op)) not in (op["old_hash"], op["new_hash"]):
                raise Stop(f"{op['slug']} {op['ts']}: the stored record is neither old nor new; nothing written")
    sids = {slug: sid for sid, slug in rebuild_profiles._players(store).items()}
    for op in ops:
        if "log" in op:
            _write_log(store, journal, made, op, sids[op["slug"]], False)
    for (slug, month), group in sorted(groups.items()):
        _write_month(store, journal, slug, month, group, False, made)
    times = _times(store, {o["slug"] for o in ops}, updated, journal)
    _commit(store, journal, lambda s: _derive(s, ops, times))
    _commit(store, journal, _recount, only=TOTALS)


def apply(store, manifest, journal=None) -> None:
    ops = _check_manifest(manifest, store)
    _apply(store, ops, journal, manifest.get("updated"),
           _made_path(journal, manifest["id"]) if journal else None)


def _restamp(store, manifest) -> None:
    """After an undo: a patched player's parser stamp goes back to what it was at plan time."""
    for slug, parser in manifest["parsers"].items():
        got = store.get(handler.blob_key(slug))
        doc = handler._unpack(got[0]) if got else None
        if doc and doc.get("parser") == manifest["parser"] != parser:
            store.put(handler.blob_key(slug), handler._pack({**doc, "parser": parser}), {}, got[2])


def _unstamp(store, path) -> None:
    """Puts back what stamp moved, each field only where it still holds what stamp wrote. Whatever else a
    later upload changed stays."""
    had = _stamped(path)
    for slug, fields in sorted(had["profiles"].items()):
        _scope(store)
        for _ in range(TRIES):
            got = store.get(handler.blob_key(slug))
            if not got:
                break
            doc = handler._unpack(got[0])
            new = dict(doc)
            if "parser" in fields and new.get("parser") == fields["parser"][1]:
                new["parser"] = fields["parser"][0]
            built = new.get("built")
            if "known" in fields and isinstance(built, dict) and built.get("known") == fields["known"][1]:
                new["built"] = {**built, "known": fields["known"][0]}
            if new == doc:
                break
            try:
                store.put(handler.blob_key(slug), handler._pack(new), got[3], got[2])
                break
            except handler.StoreConflict:
                continue
        else:
            raise Stop(f"{slug}: the profile kept changing; run undo again")
    if "table" in had:
        before, wrote = had["table"]
        got = store.get(rebuild_scope.SIDECAR_KEY)
        if got and handler._unpack(got[0]) == wrote:
            try:
                if before is None:
                    store.delete(rebuild_scope.SIDECAR_KEY, got[2])
                else:
                    store.put(rebuild_scope.SIDECAR_KEY, handler._pack(before), {}, got[2])
            except handler.StoreConflict:
                raise Stop("the rebuild marker changed during undo; run undo again") from None
    path.unlink(missing_ok=True)


def undo(store, manifest, journal=None) -> list:
    """Takes back what the journal shows this manifest changed. Returns the (slug, ts) left as they are
    because they changed since the patch or the patch did not change them."""
    ops = _check_manifest(manifest, store, code=False)
    if journal is None:
        raise Stop("undo needs the journal of the apply")
    _owe_again(store, manifest)
    path = _made_path(journal, manifest["id"])
    made = _made(path)
    ours = [o for o in ops if ("run", o["slug"], o["ts"]) in made]
    left = [o for o in ops if o not in ours
            and record_hash(_live(_month_runs(store, o["slug"], handler.month_of(o["ts"])), o)) != o["old_hash"]]
    for (slug, month), group in sorted(_by_month(ours).items()):
        left += _write_month(store, journal, slug, month, group, True)
    players = rebuild_profiles._players(store)
    sids = {slug: sid for sid, slug in players.items()}
    left += [o for o in ops if ("log", o["slug"], o["ts"]) in made
             and not _write_log(store, journal, path, o, sids[o["slug"]], True)]
    times = _times(store, {o["slug"] for o in ops}, manifest.get("updated"), journal)
    # a player who uploaded since keeps every held ID: one too many only costs a rebuild
    uploaded = _uploaded(store, manifest, players)
    restore = {o["slug"]: manifest["built"].get(o["slug"]) for o in ours
               if o["new"] is None and o["slug"] not in uploaded}
    taken = {(o["slug"], o["ts"]) for o in ours}
    _commit(store, journal, lambda s: _derive(s, ops, times, taken, restore))
    _commit(store, journal, lambda s: _restamp(s, manifest))
    _unstamp(store, _stamped_path(journal, manifest["id"]))
    _commit(store, journal, _recount, only=TOTALS)
    kept = {(o["slug"], o["ts"]) for o in left}
    _mark(path, drop=[m for m in made if m[1:] not in kept])
    return sorted(kept)


class _Only(compare_runs.Overlay):
    """An overlay whose raw/ listing of one player holds only the chosen uploads."""

    def __init__(self, base, prefix, keys):
        super().__init__(base)
        self.prefix, self.keys = prefix, set(keys)

    def list_modified(self, prefix):
        found = super().list_modified(prefix)
        return [(k, when) for k, when in found if k in self.keys] if prefix == self.prefix else found


def recompute(store, steam_id, slug, keys=None, stored_logs=(), ids=None) -> tuple[dict, dict, set]:
    """(stored {ts: [records]}, rebuilt the same, ts this code holds or refuses) of one player; writes nothing.
    `keys` rebuilds from those raw uploads only: the result then holds for the runs they alone name.
    The runs in `stored_logs` also read their stored log when it is fuller than the latest copy's.
    A set passed as `ids` gets the IDs runs were held for."""
    held, guarded, parsed, real = set(), set(), set(), handler.spool_upload

    def spy(body, sid, spool, *args, **kwargs):
        try:
            return real(body, sid, spool, *args, **kwargs)
        finally:
            parsed.update(spool.ts)
            guarded.update(kwargs.get("guarded") or ())
            held.update(args[0].get("ts", ()) if args else ())
            if ids is not None and args:
                ids.update(args[0].get("ids", ()))

    short = handler.Spool.short_logs

    def with_stored(spool):
        return {**short(spool), **{ts: spool._events[ts][0] for ts in stored_logs if ts in spool._events}}

    over = compare_runs.Overlay(store) if keys is None else _Only(store, f"raw/{steam_id}/", keys)
    old = compare_runs._runs(store, slug)
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), \
            mock.patch.object(handler, "spool_upload", spy), \
            mock.patch.object(handler.Spool, "short_logs", with_stored):
        handler.rebuild_profile(over, steam_id, lookup_name=lambda _: "player", allow_drop=set(old))
    return old, compare_runs._runs(over, slug), (held | guarded) - parsed


def uploads(store, steam_id, before: float | None = None) -> dict:
    """{hash: key} of a player's raw uploads."""
    return {hashlib.sha256(store.get(key)[0]).hexdigest(): key
            for key, when in store.list_modified(f"raw/{steam_id}/")
            if handler.RAW_KEY_RE.match(key) and (before is None or when <= before)}


def _fullest_logs(store, keys, steam_id, wanted) -> dict:
    """{ts: the fullest cleaned log these uploads hold} for the wanted runs."""
    best = {}
    for key in sorted(keys):
        with handler.Spool() as spool, contextlib.redirect_stdout(io.StringIO()):
            try:
                handler.spool_upload(store.get(key)[0], steam_id, spool, {})
            except handler.IngestError:
                continue
            for ts, log in spool.telemetry():
                if ts in wanted and _events(log) >= _events(best.get(ts)):
                    best[ts] = log
    return best


def _scope(store) -> None:
    getattr(store, "new_scope", lambda: None)()


def object_hashes(store) -> dict:
    """{key: what changes when its bytes do}: the listing's ETag on a bucket, else the sha256."""
    s3 = getattr(store, "_s3", None)
    if s3 is not None:
        pages = (page for prefix in BUCKET_DATA
                 for page in s3.get_paginator("list_objects_v2").paginate(Bucket=store._bucket, Prefix=prefix))
        return {o["Key"]: o["ETag"] for page in pages for o in page.get("Contents", [])}
    out, root = {}, store._root
    for folder, _, names in os.walk(root):
        for name in names:
            if not name.endswith((".meta.json", ".part")):
                path = Path(folder) / name
                out[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def _is_summary(key: str) -> bool:
    return key.startswith("users/") and key.count("/") == 1 and not key.startswith("users/_") and key.endswith(".json.gz")


def _content(store, key, unstamped=False) -> str | None:
    got = store.get(key)
    if got is None:
        return None
    try:
        doc = handler._unpack(got[0])
    except Exception:  # noqa: BLE001 -- not a packed object: its bytes
        return hashlib.sha256(got[0]).hexdigest()
    if unstamped:
        doc = {k: v for k, v in doc.items() if k != "parser"}
        if isinstance(doc.get("built"), dict):
            doc["built"] = {k: v for k, v in doc["built"].items() if k != "known"}
    return _digest(doc)


def seed_baseline(store, compare, parser: int, path: Path, before: float | None = None) -> int:
    """Record that every raw upload the clean comparison covered gives the stored records under `parser`,
    and the start times in each. A bare list (a comparison from before it recorded what it covered) covers
    the uploads here up to `before`."""
    bare = isinstance(compare, list)
    if compare if bare else compare["differences"] or compare["failed"]:
        raise Stop("the comparison is not clean, so it cannot seed a baseline")
    doc = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    hashes, index = set(doc.get(str(parser), [])), doc.setdefault("index", {})
    if bare:
        for steam_id in rebuild_profiles._players(store):
            _scope(store)
            for found, key in uploads(store, steam_id, before).items():
                hashes.add(found)
                if found not in index:
                    index[found] = compare_runs.upload_starts(store.get(key)[0])
    else:
        for player in compare["covered"].values():
            hashes.update(player["uploads"])
            index.update(player["uploads"])
    doc[str(parser)] = sorted(hashes)
    path.write_text(json.dumps(doc), encoding="utf-8")
    return len(hashes)


def _target(item: dict, live) -> dict | None:
    """The new record a listed operation asks for, given the stored one."""
    name = f"{item['slug']} {item['ts']}"
    if item.get("remove"):
        return None
    if "change" in item:  # a compare_runs entry: only the differing fields, with Steam IDs hidden
        if item["change"] != "changed":
            raise Stop(f"{name}: a run listed as {item['change']} cannot be patched")
        if compare_runs.redacted({f: live[f] for f in item["fields"] if f in live}) != item["old"]:
            raise Stop(f"{name}: the stored record is not the one that was compared")
        if "<id>" in json.dumps(item["new"]):
            raise Stop(f"{name}: a new value holds a hidden Steam ID")
        return {**{k: v for k, v in live.items() if k not in item["fields"]}, **item["new"]}
    return {k: v for k, v in {**live, **item["set"]}.items() if k not in item.get("unset", ())}


def plan(store, items: list, stage: str, old_parser: int, baseline: dict, compare: dict, old_check=None) -> dict:
    """The manifest for `items`; writes nothing. old_check(store, steam_id, slug) -> differences under the
    old parser, for a player with uploads the baseline lacks; without it they are refused."""
    excluded, listed = [], []
    for i in items:
        (excluded if "exclude" in i else listed).append(i)
    differing = {(d["slug"], d["ts"]) for d in (compare.get("differences", ()) if isinstance(compare, dict) else ())
                 if "exclude" not in d}
    for i in excluded:
        name = f"{i['slug']} {i['ts']}"
        if not isinstance(i["exclude"], str) or not i["exclude"].strip():
            raise Stop(f"{name}: an exclusion needs a reason")
        if {"set", "unset", "remove", "change"} & i.keys():
            raise Stop(f"{name}: an excluded run cannot also be changed")
        if (i["slug"], i["ts"]) not in differing:
            raise Stop(f"{name}: excluded but not a difference in the comparison")
    items, every = listed, items
    from_compare = all("change" in i for i in items)
    _version_one(items, from_compare)
    if not isinstance(compare, dict) or "covered" not in compare:
        raise Stop("the comparison does not say what it covered; run tools/compare_runs.py again")
    if compare["code"] != compare_runs.code_digest():
        raise Stop("the code or game data differs from what was compared")
    if compare["failed"]:
        raise Stop("the comparison did not rebuild every player")
    players = {slug: sid for sid, slug in rebuild_profiles._players(store).items()}
    wanted = {(i["slug"], i["ts"]): i for i in items}
    skip = {(i["slug"], i["ts"]) for i in excluded}
    if not every or len(wanted.keys() | skip) != len(every):
        raise Stop("the list is empty or names a run twice")
    unknown = sorted({s for s, _ in wanted.keys() | skip} - players.keys())
    if unknown:
        raise Stop(f"no such player: {', '.join(unknown)}")
    gone = sorted(compare["covered"].keys() - players.keys())
    if gone:
        raise Stop(f"compared players are gone: {', '.join(gone)}")
    known, index = set(baseline.get(str(old_parser), [])), baseline.get("index", {})
    problems, ops, replay, parsers, unbaselined = [], [], {}, {}, 0
    records_now, stored_log, built = {}, {}, {}
    _scope(store)
    objects = object_hashes(store)  # first: an upload landing while this runs counts as one after plan
    for slug, steam_id in sorted(players.items()):
        _scope(store)
        covered = compare["covered"].get(slug, {"uploads": {}, "records": {}})
        here = uploads(store, steam_id)
        if covered["uploads"].keys() - here.keys():
            problems.append(f"{slug}: a compared upload is gone")
            continue
        starts = {h: index[h] if h in index else covered["uploads"][h] if h in covered["uploads"]
                  else compare_runs.upload_starts(store.get(key)[0]) for h, key in here.items()}
        fresh = {ts for h in here.keys() - covered["uploads"].keys()
                 for ts in compare_runs.upload_starts(store.get(here[h])[0])}
        old = compare_runs._runs(store, slug)
        records_now[slug] = {str(ts): sorted(map(record_hash, rs)) for ts, rs in old.items()}
        before = len(problems)
        for ts in sorted(old.keys() | {int(t) for t in covered["records"]}):
            if ts not in fresh and sorted(map(record_hash, old.get(ts, []))) != covered["records"].get(str(ts), []):
                problems.append(f"{slug} {ts}: the stored record changed since the comparison")
        if len(problems) > before:
            continue
        mine = {ts for s, ts in wanted if s == slug}
        left_out = {ts for s, ts in skip if s == slug}
        for d in compare["differences"]:
            if d["slug"] == slug and d["ts"] not in mine | left_out and d["ts"] not in fresh:
                problems.append(f"{slug} {d['ts']}: differs but is not listed")
        missing = sum(h not in known for h in here)
        unbaselined += missing
        if mine and missing:
            if old_check is None:
                problems.append(f"{slug}: {missing} upload(s) not in the baseline and no old code to check them")
            elif old_check(store, steam_id, slug):
                problems.append(f"{slug}: the old code does not give the stored records")
        need = mine | fresh
        if not need:
            continue
        chosen = sorted(h for h in here if need & set(starts[h]))
        source, logs, ids = compare_runs.Overlay(store), {}, set()
        restored = {ts for ts in mine if not wanted[slug, ts].get("remove")}
        for ts, log in _fullest_logs(store, [here[h] for h in chosen], steam_id, restored).items():
            key = handler.telemetry_key(steam_id, ts)
            try:
                stored = _doc(store, key)
            except Exception:  # noqa: BLE001 -- undo could not put it back
                problems.append(f"{slug} {ts}: the stored log cannot be read")
                continue
            if _events(log) > _events(stored):
                logs[ts] = {"log": log, "log_old": stored}
                source.put(key, handler._pack(log), {}, source.etag(key))  # the replays read it, as after apply
        _, new, filtered = recompute(source, steam_id, slug, [here[h] for h in chosen], ids=ids)
        for d in compare_runs.differences(slug, old, new):
            if d["ts"] in fresh and d["ts"] not in mine | left_out:
                problems.append(f"{slug} {d['ts']}: differs but is not listed")
        if not mine:
            continue
        summary = _doc(store, handler.blob_key(slug))
        if summary.get("v", 1) < 2:
            problems.append(f"{slug}: not in month files")
            continue
        replay[slug], parsers[slug] = chosen, summary.get("parser", 0)
        targets = {}
        for ts in sorted(mine):
            item, records = wanted[slug, ts], old.get(ts, [])
            if len(records) != 1:
                problems.append(f"{slug} {ts}: {len(records)} stored records")
                continue
            live = records[0]
            if item.get("old_hash") not in (None, record_hash(live)):
                problems.append(f"{slug} {ts}: old hash does not match")
                continue
            targets[ts] = (live, _target(item, live))

        def rebuilds(ts, found):
            return [record_hash(r) for r in found.get(ts, [])] == [record_hash(targets[ts][1])]

        short = [ts for ts, (_, target) in targets.items() if target is not None and not rebuilds(ts, new)]
        if short:  # a restore: what the raw uploads give with the stored log read as well
            logged = recompute(source, steam_id, slug, [here[h] for h in chosen], short)[1]
            stored_log[slug] = [ts for ts in short if rebuilds(ts, logged)]
            new = {**new, **{ts: logged[ts] for ts in stored_log[slug]}}
        for ts, (live, target) in targets.items():
            if target is None:
                if ts not in filtered:
                    problems.append(f"{slug} {ts}: the upload filter would not hold this run")
                    continue
            elif ts in filtered or not rebuilds(ts, new):
                problems.append(f"{slug} {ts}: not what this code rebuilds from the raw upload")
                continue
            op = {"slug": slug, "ts": ts, "old": live, "new": target,
                  "old_hash": record_hash(live), "new_hash": record_hash(target), **logs.get(ts, {})}
            if target is None:
                op["held"] = sorted(ids)
                built[slug] = summary.get("built")
            if target is None or (_excluded(target) and not _excluded(live)):
                op["coop"] = [{**e, "seed": seed} for seed, at in handler._coop_runs([live])
                              for e in (_doc(store, handler.coop_key(seed)) or {}).get("runs", [])
                              if e["slug"] == slug and e["ts"] == at]
            ops.append(op)
    if problems:
        raise Stop("\n".join(problems))
    _version_one(ops, from_compare)  # a fuller log in the raw uploads would be written
    _scope(store)
    after = compare_runs.Overlay(store)
    got = store.get(handler.INDEX_KEY)
    listed = _listed(got[0]) if got else {}
    updated = {s: listed[s] for s in {o["slug"] for o in ops} if s in listed}
    with contextlib.redirect_stdout(io.StringIO()):
        _apply(after, ops, None, updated)
    written = {k: _content(after, k) for k in [*after.written, *after.gone]}
    summaries = {k: _content(after, k, unstamped=True) for k in objects if _is_summary(k)}
    for op in ops:
        mine = records_now[op["slug"]]
        if op["new"] is None:
            mine.pop(str(op["ts"]), None)
        else:
            mine[str(op["ts"])] = [op["new_hash"]]
    index = {p["slug"]: _digest(p) for p in (_doc(after, handler.INDEX_KEY) or {}).get("players", [])}
    manifest = {"from_compare": from_compare, "code": compare["code"], "destination": getattr(store, "_bucket", None), "built": built,
                "updated": updated, "records": records_now, "index": index, "stored_log": stored_log, "stage": stage, "old_parser": old_parser, "parser": handler.run.PARSER_VERSION,
                "unbaselined": unbaselined, "ops": ops, "excluded": excluded, "replay": replay, "parsers": parsers,
                "objects": objects, "after": written, "summaries": summaries,
                "totals": {"stored": _counts(store), "after": _counts(after)}}
    manifest = json.loads(json.dumps(manifest))  # digest what a reader of the file gets
    return {"id": _manifest_digest(manifest), **manifest}


def _counts(store) -> dict:
    total = _doc(store, handler.STATS_KEY) or handler.empty_stats()
    return {"allRuns": total["allRuns"], "solo": total["solo"]["runs"], "multi": total["multi"]["runs"]}


def summary_lines(store, manifest) -> list[str]:
    """Runs, files, bytes and site totals before and after."""
    ops = manifest["ops"]
    months = _by_month(ops)
    keys = {handler.month_key(s, m) for s, m in months}
    size = sum(len(store.get(k)[0]) for k in keys)
    return [f"runs {len(ops)}, players {len({o['slug'] for o in ops})}, month files {len(months)}, "
            f"{size / 1e6:.2f} MB, uploads replayed {sum(map(len, manifest['replay'].values()))}, "
            f"uploads outside the baseline {manifest['unbaselined']}",
            f"derived files changed: {len(manifest['after'].keys() - keys)}",
            f"totals stored {manifest['totals']['stored']}", f"totals after  {manifest['totals']['after']}",
            *(compare_runs.redacted(f"excluded {e['slug']} {e['ts']}: {e['exclude']}") for e in manifest["excluded"])]


def _parsed(store, keys, steam_id) -> tuple[dict, set]:
    """({ts: record hashes}, telemetry digests) that these uploads give on their own, as an upload reads them."""
    records, logs = {}, set()
    over = compare_runs.Overlay(store)
    for key in keys:
        with handler.Spool() as spool, contextlib.redirect_stdout(io.StringIO()):
            try:
                handler.spool_upload(store.get(key)[0], steam_id, spool, {}, versions=handler.new_registry(over))
            except handler.IngestError:
                continue
            for month in spool.months():
                for r in spool.runs(month):
                    records.setdefault(r["ts"], set()).add(record_hash(r))
            logs.update((ts, _digest(log)) for ts, log in spool.telemetry())
    return records, logs


def _uploaded(store, manifest, players) -> dict:
    """{slug or Steam ID without a profile: (Steam ID, new raw keys)} of who uploaded after plan."""
    out = {}
    for key, _ in store.list_modified("raw/"):
        match = handler.RAW_KEY_RE.match(key)
        if match and key not in manifest["objects"]:
            sid = match.group(1)
            out.setdefault(players.get(sid, sid), (sid, []))[1].append(key)
    return out


def _check_uploaded(store, manifest, slug, steam_id, fresh) -> tuple[list[str], set]:
    """(records nothing explains, telemetry the new uploads give) of one player who uploaded after plan."""
    out, listed = [], {o["ts"] for o in manifest["ops"] if o["slug"] == slug}
    planned = manifest["records"].get(slug, {})
    now = compare_runs._runs(store, slug)
    out += [f"{slug} {ts}: the record is gone" for ts in planned if int(ts) not in now and int(ts) not in listed]
    changed = {ts for ts, rs in now.items() if ts not in listed and sorted(map(record_hash, rs)) != planned.get(str(ts))}
    alone, logs = _parsed(store, fresh, steam_id)
    if changed:
        chosen = [key for key in uploads(store, steam_id).values()
                  if changed & set(compare_runs.upload_starts(store.get(key)[0]))]
        _, new, filtered = recompute(store, steam_id, slug, chosen)
        for ts in sorted(changed):
            have = [record_hash(r) for r in now[ts]]
            replayed = ts not in filtered and have == [record_hash(r) for r in new.get(ts, [])]
            named = any(ts in compare_runs.upload_starts(store.get(k)[0]) for k in chosen)
            if not (len(have) == 1 and named and (replayed or have[0] in alone.get(ts, ()))):
                out.append(f"{slug} {ts}: changed and not what their uploads give")
    return out, logs


def _coop_unexplained(store, key, players) -> bool:
    """A co-op file (or its absence) unlike what the stored runs and uploads of everyone in that game give,
    built from nothing."""
    doc = _doc(store, key)
    holders = {}  # Steam ID -> (slug, every stored run, those of this game)
    for sid, slug in sorted(players.items(), key=lambda x: x[1]):
        _scope(store)
        stored = compare_runs._runs(store, slug)
        mine = {ts for ts, rs in stored.items()
                if any(isinstance(r.get("seed"), str) and handler.coop_key(r["seed"]) == key for r in rs)}
        if mine:
            holders[sid] = (slug, set(stored), mine)
    given = {(slug, ts) for slug, _, mine in holders.values() for ts in mine}
    if doc is not None and any((e["slug"], e["ts"]) not in given for e in doc["runs"]):
        return True
    over = compare_runs.Overlay(store)
    over.delete(key)
    for sid, (_, stored, mine) in holders.items():
        chosen = [k for k in uploads(store, sid).values() if mine & set(compare_runs.upload_starts(store.get(k)[0]))]
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            over = _Only(over, f"raw/{sid}/", chosen)  # each player's replay is layered on the last
            handler.rebuild_profile(over, sid, lookup_name=lambda _: "player", allow_drop=stored)
    return _doc(over, key) != doc


def _links_unexplained(store, slug) -> bool:
    """A links file unlike what the co-op files give."""
    runs = [r for rs in compare_runs._runs(store, slug).values() for r in rs]
    mine = handler._coop_runs(runs)
    held = (_doc(store, handler.links_key(slug)) or {}).get("runs", {})
    if set(held) - {str(ts) for _, ts in mine}:
        return True
    return handler.links_key(slug) in _changes(
        store, lambda s: handler._refresh_links(s, slug, {seed: set() for seed, _ in mine}))[1]


def _untied(doc: dict) -> dict:
    """Totals without who holds a record: among equal times that is whoever was counted first, which an
    upload's own addition and a recount order differently."""
    return {k: {**v, "records": {n: r["mins"] for n, r in v.get("records", {}).items()}}
            if k in handler.MODES else v for k, v in doc.items()}


def verify(store, manifest, stamped=False, seen=None) -> list[str]:
    """What is not as a finished patch leaves it: records, any object unlike the plan that no later upload
    explains, the patched runs unlike a replay of their uploads, derived files, totals. `stamped` allows
    moved parser stamps. A dict passed as `seen` gets each profile's summary ETag from before the checks."""
    ops = _check_manifest(manifest, store)
    _scope(store)
    if seen is not None:
        seen.update({slug: store.etag(handler.blob_key(slug)) for slug in rebuild_profiles._players(store).values()})
    out = [f"{o['slug']} {o['ts']}: not patched" for o in ops
           if record_hash(_live(_month_runs(store, o["slug"], handler.month_of(o["ts"])), o)) != o["new_hash"]]
    for e in manifest.get("excluded", ()):
        runs = _month_runs(store, e["slug"], handler.month_of(e["ts"]))
        have = sorted(record_hash(r) for r in runs if r["ts"] == e["ts"])
        if have != manifest["records"].get(e["slug"], {}).get(str(e["ts"]), []):
            out.append(f"{e['slug']} {e['ts']}: the excluded record changed since plan")
    sids = {slug: sid for sid, slug in rebuild_profiles._players(store).items()}
    out += [f"{o['slug']} {o['ts']}: the log is not restored" for o in ops if "log" in o
            and _events(_doc(store, handler.telemetry_key(sids[o["slug"]], o["ts"]))) < _events(o["log"])]
    now, before, after = object_hashes(store), manifest["objects"], manifest["after"]
    players = rebuild_profiles._players(store)
    touched, logs = _uploaded(store, manifest, players), {}
    for slug, (sid, fresh) in sorted(touched.items()):
        _scope(store)
        if sid in players:
            found, logs[sid] = _check_uploaded(store, manifest, slug, sid, fresh)
            out += found
        else:
            logs[sid] = _parsed(store, fresh, sid)[1]

    def from_upload(key) -> bool:
        parts = key.split("/")
        if parts[0] == "raw":
            return key not in before and bool(handler.RAW_KEY_RE.match(key))
        if not touched:
            return False
        if parts[0] == "ids":
            return key not in before and parts[1].removesuffix(".json.gz") in logs
        if parts[0] == "telemetry":
            doc = _doc(store, key)
            return doc is not None and (int(parts[2].removesuffix(".json.gz")), _digest(doc)) in logs.get(parts[1], ())
        if parts[0] == "coop":
            return not _coop_unexplained(store, key, players)
        if key in TOTALS:
            return True  # compared with a recount below
        if key == handler.INDEX_KEY:
            listed = {p["slug"]: _digest(p) for p in (_doc(store, key) or {}).get("players", [])}
            return all(listed.get(s) == manifest["index"].get(s)
                       for s in listed.keys() | manifest["index"].keys() if s not in touched)
        slug = parts[1].removesuffix(".json.gz")
        if len(parts) == 3 and key == handler.links_key(slug):
            return not _links_unexplained(store, slug)
        if slug not in touched or key not in now:
            return False
        if len(parts) == 2:
            planned = manifest["parsers"].get(slug)
            if planned is None:  # not a listed player: the stamp in the planned summary is not kept
                return True
            return _doc(store, key).get("parser") in (planned, manifest["parser"] if stamped else planned)
        return True  # months: record by record above; seeds: compared with a recompute below

    for key in sorted(now.keys() | before.keys() | after.keys()):
        if not key.startswith((*BUCKET_DATA, rebuild_scope.SIDECAR_KEY)) or key.startswith(NOT_OURS):
            continue
        ok = _content(store, key) == after[key] if key in after else now.get(key) == before.get(key)
        if not ok and stamped:
            if key == rebuild_scope.SIDECAR_KEY:
                ok = True
            elif _is_summary(key) and key in now:
                got = _doc(store, key)
                ok = (got.get("parser") == manifest["parser"]
                      and _content(store, key, unstamped=True) == manifest["summaries"].get(key))
        if not ok and not from_upload(key):
            out.append(f"not as planned: {key}")
    for slug, chosen in sorted(manifest["replay"].items()):
        _scope(store)
        here = uploads(store, sids[slug])
        keys = [here[h] for h in chosen if h in here]
        mine = {o["ts"] for o in ops if o["slug"] == slug}
        keys += [k for k in touched.get(slug, (None, []))[1]
                 if mine & set(compare_runs.upload_starts(store.get(k)[0]))]
        _, new, filtered = recompute(store, sids[slug], slug, keys, manifest["stored_log"].get(slug, ()))
        for o in ops:
            if o["slug"] != slug:
                continue
            rebuilt = [record_hash(r) for r in new.get(o["ts"], [])]
            if (o["ts"] not in filtered) if o["new"] is None else rebuilt != [o["new_hash"]]:
                out.append(f"{slug} {o['ts']}: differs from the rebuild")
    _scope(store)

    times = _times(store, {o["slug"] for o in ops}, manifest.get("updated"))

    def derive(s):
        _derive(s, ops, times)
        for slug in sorted(touched.keys() & sids.keys() - {o["slug"] for o in ops}):
            _derive_player(s, slug, [], 0)

    out += [f"stale: {k}" for k in _changes(store, derive)[1]]
    counted, keys = _changes(store, _recount)
    out += [f"stale: {k}" for k in keys if k in TOTALS
            and not (touched and _untied(_doc(store, k)) == _untied(_doc(counted, k)))]
    return out


def _names(doc, runs) -> bool:
    """Whether any row anywhere in `doc` is one of `runs`, {(slug, ts)}."""
    if isinstance(doc, dict):
        return (doc.get("slug"), doc.get("ts")) in runs or any(_names(v, runs) for v in doc.values())
    return isinstance(doc, list) and any(_names(v, runs) for v in doc)


def nightly(store, manifest) -> tuple[list[str], list[str]]:
    """(files still listing a removed run, files built before the apply). The apply's time is when the
    patched month files were last written; a later write only makes a file count as old for longer."""
    ops = manifest["ops"]
    if not ops:
        return [], []
    _scope(store)
    times = lambda key: dict(store.list_modified(key)).get(key)
    applied = [times(handler.month_key(s, m)) or times(handler.blob_key(s)) for s, m in _by_month(ops)]
    applied = float("inf") if None in applied else max(applied)
    removed = {(o["slug"], o["ts"]) for o in ops if o["new"] is None}
    listed, old = [], []
    for key in NIGHTLY:
        got = store.get(key)
        if got is None:
            continue
        doc = handler._unpack(got[0])
        if _names(doc, removed):
            listed.append(f"stale: {key} still lists a removed run")
        elif not (doc.get("built") or times(key)) > applied:
            old.append(f"stale until the nightly job runs: {key}")
    return listed, old


def _marker_gate(store, manifest, known: str) -> tuple | None:
    """(S3 client, marker ETag, inputs to write, or None when already written) for stamp's write of the
    deploy's rebuild marker (tools/deploy.py); None without a bucket or a parser change. Refuses unless
    this code is deployed: the marker shows its inputs as patch_owed, or rolled_back with the same inputs."""
    s3 = getattr(store, "_s3", None)
    if s3 is None or manifest["parser"] == manifest["old_parser"]:
        return None
    deploy = compare_runs.deploy
    inputs = deploy.profile_rebuild_inputs()
    previous, etag = deploy.read_rebuild_marker(s3, store._bucket)
    mine = inputs["parser_version"] == manifest["parser"] and inputs["known_ids_sha256"] == known
    if mine and previous == inputs:
        return s3, etag, None
    old = previous if isinstance(previous, dict) else {}
    owed = (old.get("patch_owed") == inputs and old.get("parser_version") == manifest["old_parser"]
            and all(old.get(k) == inputs.get(k) for k in ("derivation", "stats_layout")))
    rolled = bool(old.get("rolled_back")) and all(old.get(k) == v for k, v in inputs.items())
    if not mine or old.get("reason") == deploy.UNFINISHED or not (owed or rolled):
        raise Stop("not stamped: the deploy's rebuild marker does not show this code as deployed "
                   "and owed this patch")
    return s3, etag, inputs


def _owe_again(store, manifest) -> None:
    """Before an undo takes back a stamped patch: a clean marker of the patch's parser says owed again."""
    s3 = getattr(store, "_s3", None)
    if s3 is None or manifest["parser"] == manifest["old_parser"]:
        return
    deploy = compare_runs.deploy
    marker, etag = deploy.read_rebuild_marker(s3, store._bucket)
    if (not isinstance(marker, dict) or {"patch_owed", "reason", "rolled_back"} & marker.keys()
            or marker.get("parser_version") != manifest["parser"]):
        return
    deploy.write_rebuild_marker(
        s3, store._bucket, {**marker, "parser_version": manifest["old_parser"], "patch_owed": marker}, etag)


def stamp(store, manifest, journal=None) -> tuple[int, int, bool]:
    """Move every profile's stamp to this parser, then the rebuild markers. Only after verify passes, and
    only a summary verify saw. Returns (stamps moved, profiles left for a rebuild: another parser, or no
    summary, whether the deploy's rebuild marker was written). The journal gets each stamp before it is
    moved, for undo."""
    if journal is None:
        raise Stop("stamp needs the journal of the apply")
    seen = {}
    found = verify(store, manifest, stamped=True, seen=seen)
    if found:
        raise Stop("not stamped, verify fails:\n" + "\n".join(found))
    if manifest["parser"] != handler.run.PARSER_VERSION:
        raise Stop("the manifest was planned with another parser")
    marker = store.etag(rebuild_scope.SIDECAR_KEY)
    ctx = rebuild_scope.Context(manifest["parser"], handler.known_ids_digest(), handler.table_ids())
    if ctx.new_hash is None:
        raise Stop("no known-ID table here, so nothing can be stamped")
    gate = _marker_gate(store, manifest, ctx.new_hash)
    moved = left = 0
    path = _stamped_path(journal, manifest["id"])
    record = _stamped(path)

    def note(slug, **fields):
        have = record["profiles"].setdefault(slug, {})
        for name, pair in fields.items():
            have.setdefault(name, pair)  # the first original stays
        _note_stamp(path, record)

    for steam_id, slug in sorted(rebuild_profiles._players(store).items(), key=lambda x: x[1]):
        _scope(store)
        got = store.get(handler.blob_key(slug))
        doc = handler._unpack(got[0]) if got else None
        have = rebuild_scope.stamp_of(doc)
        parser = doc.get("parser") if isinstance(doc, dict) and doc.get("v", 1) >= 2 else None
        if parser not in (manifest["old_parser"], ctx.target_parser):
            left += 1
            continue
        if have is None:  # created by an upload: no "built" stamp to move, only the parser
            if parser != ctx.target_parser:
                if got[2] != seen.get(slug):
                    raise Stop(f"{slug}: the profile changed since it was verified; run stamp again")
                note(slug, parser=[parser, ctx.target_parser])
                try:
                    store.put(handler.blob_key(slug), handler._pack({**doc, "parser": ctx.target_parser}), {}, got[2])
                except handler.StoreConflict:
                    raise Stop(f"{slug}: the profile changed while being stamped; the marker is not written") from None
                moved += 1
            continue
        current = (have[0], have[1]["known"]) == (ctx.target_parser, ctx.new_hash)
        if not current and got[2] != seen.get(slug):
            raise Stop(f"{slug}: the profile changed since it was verified; run stamp again")
        decision = rebuild_scope.Decision(steam_id, slug, "current" if current else "advance",
                                          "current" if current else "advance", got[2], doc)
        if not current:
            note(slug, parser=[parser, ctx.target_parser], known=[have[1]["known"], ctx.new_hash])
        try:
            moved += rebuild_scope.advance(store, decision, ctx)
        except handler.StoreConflict:
            raise Stop(f"{slug}: the profile changed while being stamped; the marker is not written") from None
    table = {"digest": ctx.new_hash, "ids": sorted(ctx.new_ids or ())}
    try:
        was = _doc(store, rebuild_scope.SIDECAR_KEY)
    except (OSError, ValueError):  # unreadable means unknown, as for read_sidecar
        was = None
    record.setdefault("table", [was, table])
    _note_stamp(path, record)
    try:
        store.put(rebuild_scope.SIDECAR_KEY, handler._pack(table), {}, marker)
    except handler.StoreConflict:
        raise Stop("the rebuild marker changed while stamping; run stamp again") from None
    if gate is None or left or gate[2] is None:
        return moved, left, False
    s3, etag, inputs = gate
    compare_runs.deploy.write_rebuild_marker(s3, store._bucket, inputs, etag)  # conditional on the marker gated
    return moved, left, True


def _check_changed(args, manifest) -> None:
    """Starts the data check of the runs a bucket write touched; it is not waited for and never raises."""
    if args.bucket:
        try:
            import daily_data_check
            daily_data_check.start_for_runs([(o["slug"], o["ts"]) for o in manifest["ops"]], args.stage)
        except Exception as e:  # noqa: BLE001 - a patch that worked must not fail here
            print(f"WARNING: the check of the changed runs was NOT started ({type(e).__name__}). "
                  "Run it: python tools/daily_data_check.py --runs SLUG:TS", file=sys.stderr, flush=True)


def synced_folder(bucket: str) -> Path | None:
    """The synced copy of a stage's data bucket (tools/s3_cache.py), which may be out of date."""
    stage = next((s for s, b in compare_runs.deploy.DATA_BUCKETS.items() if b == bucket), None)
    root = os.environ.get("SMST_S3_CACHE") or worktree_setup.main_checkout(_ROOT).parent / "smst-s3-cache"
    return Path(root) / stage if stage else None


def _report_reads(store) -> None:
    reads = getattr(store, "reads", None)
    if reads:
        print(f"objects from the synced copy {len(reads.from_synced)}, downloaded {len(reads.fetched)}",
              file=sys.stderr)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=("seed-baseline", "plan", "apply", "undo", "verify", "stamp"))
    where = p.add_mutually_exclusive_group(required=True)
    where.add_argument("--data", type=Path, help="folder copy of the data store")
    where.add_argument("--bucket", help="the data bucket")
    p.add_argument("--confirm-write", action="store_true", help="let apply, stamp and undo write to --bucket")
    for name in ("manifest", "journal", "baseline", "compare", "from"):
        p.add_argument(f"--{name}", type=Path, dest="source" if name == "from" else name)
    p.add_argument("--stage")
    p.add_argument("--parser", type=int)
    p.add_argument("--old-parser", type=int)
    args = p.parse_args(argv)
    need = {"seed-baseline": ("compare", "parser", "baseline"),
            "plan": ("source", "stage", "old_parser", "baseline", "manifest"),
            "apply": ("stage", "manifest", "journal"), "undo": ("stage", "manifest", "journal"),
            "stamp": ("stage", "manifest", "journal"), "verify": ("manifest",)}[args.command]
    if any(getattr(args, n) is None for n in need):
        p.error(f"{args.command} needs " + ", ".join("--from" if n == "source" else "--" + n.replace("_", "-")
                                                      for n in need))
    writes = args.command in ("apply", "undo", "stamp")
    if args.bucket and writes and not args.confirm_write:
        p.error(f"{args.command} writes to the bucket: add --confirm-write")
    if args.bucket and (writes or args.command == "plan") \
            and args.bucket != compare_runs.deploy.DATA_BUCKETS.get(args.stage):
        p.error("--bucket is not the data bucket of --stage")
    for path in (args.manifest, args.journal, args.baseline):
        if path and args.data and path.resolve().is_relative_to(args.data.resolve()):
            p.error("--manifest, --journal and --baseline must be outside --data")
    missing = compare_runs.missing_inputs(compare_runs._ROOT)
    if missing or (args.data and not args.data.is_dir()):
        print(f"Cannot run: missing {', '.join(missing) or 'the data folder'}")
        return 2
    cpu_affinity.avoid_cpu0()
    read = lambda path: json.loads(path.read_text(encoding="utf-8"))
    store = None
    try:
        if args.bucket:
            store = blob_cache.attach(handler.S3Store(args.bucket), revalidate=writes,
                                      synced=synced_folder(args.bucket))
        else:
            store = shared_dir_store.SharedDirStore(handler.DirStore(args.data), args.data)
        if args.command == "seed-baseline":
            count = seed_baseline(store, read(args.compare), args.parser, args.baseline, args.compare.stat().st_mtime)
            print(f"baseline for parser {args.parser}: {count} uploads")
        elif args.command == "plan":
            source = read(args.source)
            compare = read(args.compare) if args.compare else source
            items = source["differences"] if isinstance(source, dict) else source
            manifest = plan(store, items, args.stage, args.old_parser, read(args.baseline), compare)
            args.manifest.write_text(json.dumps(manifest), encoding="utf-8")
            print("\n".join(summary_lines(store, manifest)))
        else:
            manifest = read(args.manifest)
            if args.stage and args.stage != manifest["stage"]:
                raise Stop(f"the manifest is for stage {manifest['stage']}")
            if args.command == "apply":
                apply(store, manifest, args.journal)
                print("applied; run verify")
                _check_changed(args, manifest)
                listed, old = nightly(store, manifest)
                for line in listed + old:
                    print(line)
                return 1 if listed else 0
            elif args.command == "stamp":
                moved, left, marked = stamp(store, manifest, args.journal)
                print(f"stamped {moved}, left for a rebuild {left}; known-ID table recorded; "
                      f"deploy rebuild marker {'written' if marked else 'not written'}")
                _check_changed(args, manifest)
            elif args.command == "undo":
                left = undo(store, manifest, args.journal)
                for slug, ts in left:
                    print(f"left as is, changed since the patch: {slug} {ts}")
                print("undone")
                _check_changed(args, manifest)
                return 1 if left else 0
            else:
                found = verify(store, manifest)
                listed, old = nightly(store, manifest)
                found += listed
                print(compare_runs.redacted("\n".join(found)) or "verified")
                for line in old:
                    print(line)
                return 1 if found else 0
    except Stop as e:
        print(compare_runs.redacted(str(e)))
        return 1
    except Exception as e:  # noqa: BLE001 -- the type only: a message or key can hold a Steam ID
        print(f"Cannot run: {type(e).__name__}")
        return 2
    finally:
        _report_reads(store)
    return 0


if __name__ == "__main__":
    sys.exit(main())
