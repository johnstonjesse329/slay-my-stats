"""
tools/rebuild_profiles.py — Re-parse players' raw uploads into their profiles.

Every upload is kept as sent under raw/<steamid>/, so after a fix to run.py's
parser (with run.PARSER_VERSION bumped) the profiles it built can be rebuilt
from them. A profile's runs with no raw copy (listed in its noRaw: ones
uploaded before raw copies were kept) are left as they are; they get a raw
copy, and the fresh parse, the next time the player uploads. Runs ending
before floor 3 are omitted from the rebuilt profiles, including legacy runs.

Site-wide stats aren't touched: run tools/rebuild_stats.py afterwards.

Against a live bucket, tools/rebuild.py (the rebuild Lambda, which runs next to
the data) is the normal way. This script is the offline fallback, and the way
to rebuild local_data/. Like the Lambda, it rebuilds every profile once, then only
refreshes each rebuilt player's multiplayer links (nothing re-parsed), so ambiguous
games link using the clock gaps the first pass learned.

Usage:
    python tools/rebuild_profiles.py --stale
        Rebuild the profiles an older parser built.
    python tools/rebuild_profiles.py --all
        Rebuild every profile, and make one for anyone whose runs were all
        held (they named content the game data didn't have yet).
    python tools/rebuild_profiles.py --scoped
        What a deploy runs: rebuild only the profiles the parser or game-data change can
        affect (tools/rebuild_scope.py), move the others' build stamp forward, rebuild
        any profile it cannot vouch for, and print one line saying how many and why.
        --all stays the way to force every profile.
    python tools/rebuild_profiles.py --slug mrbean
    python tools/rebuild_profiles.py --steam-id 76561198000000001
        Rebuild one profile.
    python tools/rebuild_profiles.py --migrate
        Split profiles from before month files (every run in
        users/<slug>.json.gz) into month files, as they are: nothing is
        re-parsed. An upload does this for its own profile anyway.
    python tools/rebuild_profiles.py --measured --all
        Re-read every stored log into its run's per-floor numbers (energy and
        cards for the Keeping Up charts) and records, without re-parsing any run.
        The one way to give runs uploaded before those numbers their charts, and to
        re-derive them after the reading changes; what the log no longer gives
        is removed from the run. The deploy runs it when DERIVATION_VERSION moves.
        A run that would lose a floor it publishes first gets the fullest log in the player's raw uploads stored back
        ("restored"). A floor still lost is removed if its last attempt was abandoned, and
        otherwise keeps its published row ("kept", listed).
        --backup-dir <folder> first saves the exact bytes of every month file and log it
        replaces, under their keys, never over an existing backup; later
        contents replaced by another try are saved beside it as <key>.<hash>. tools/measured_diff.py
        lists what differs.

    python tools/rebuild_profiles.py --index
        Only fill the roster figures (wins, a10, dread, last, chars) of every
        entry in users/_index.json.gz from the stored month files. Nothing is
        re-parsed and no profile is touched; the way to enrich a local_data/
        index without S3. A rebuild fills them for the profiles it rebuilds.

    --dry-run            Report what would change without writing (and which published
                         runs a rebuild would remove).
    --allow-drop ts,ts   Start times of published runs a rebuild may remove (with --steam-id
                         or --slug). Any other removal makes that profile's rebuild refuse
                         and write nothing.
    --strict             Fail if a profile could not be rebuilt.
    --verbose            With --scoped, list the profiles rebuilt and why.
    --workers <n>        Players rebuilt at once, each in its own process (default: the CPU count
                         less 2, at most 10). The re-parse is CPU-bound Python, so threads would
                         not overlap it. --workers 1 runs serially in this process, no pool.
                         On local_data/ the processes take turns at each read and write
                         (tools/shared_dir_store.py).
    --bucket <name>      The live data bucket (needs AWS credentials);
                         otherwise local_data/ (the dev server's store).
"""

import functools
import hashlib
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT))  # the handler imports run.py
sys.path.insert(0, str(_REPO_ROOT / "infra" / "lambda" / "ingest"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import handler
import rebuild_scope
import run
from shared_dir_store import SharedDirStore

_DATA_DIR = _REPO_ROOT / "local_data"
DEFAULT_WORKERS = min(10, max(1, (os.cpu_count() or 1) - 2))

_STORE = None  # this process's store: set by main() when serial, by _init_worker() in a pool process


def _dir_store(data_dir):
    """The local store: pool processes write the same shared keys, so they take turns."""
    return SharedDirStore(handler.DirStore(data_dir), data_dir)


def _init_worker(bucket, data_dir):
    """Pool initializer: a store is not picklable, so each worker process builds its own."""
    global _STORE
    _STORE = handler.S3Store(bucket, config=handler.s3_client_config()) if bucket else _dir_store(data_dir)


def _map(fn, items, workers, bucket, store):
    """fn over items, in input order. One worker runs here with `store`; more run in a process pool
    whose processes each build their own store. A pool process that dies is a loud failure."""
    global _STORE
    items = list(items)
    if workers <= 1 or len(items) <= 1:
        _STORE = store
        yield from map(fn, items)
        return
    try:
        with ProcessPoolExecutor(max_workers=min(workers, len(items)), initializer=_init_worker,
                                 initargs=(bucket, str(_DATA_DIR))) as pool:
            yield from pool.map(fn, items)
    except BrokenProcessPool:
        sys.exit("A rebuild worker process died (BrokenProcessPool); the rebuild is incomplete. "
                 "Run it again, with --workers 1 to find the profile.")


def _rebuild_one(opts, item):
    """(steam_id, summary | None, error | None); never raises: one profile's failure (an IngestError,
    or an S3 error that outlived its retries) must not stop the pool."""
    steam_id, slug = item
    try:
        if opts["stale"]:
            got = _STORE.get(handler.blob_key(slug)) if slug else None
            version = handler._unpack(got[0]).get("parser", 0) if got else None
            if version is None or version >= run.PARSER_VERSION:
                return steam_id, None, None
        return steam_id, handler.rebuild_profile(_STORE, steam_id, dry_run=opts["dry_run"], strict=opts["strict"],
                                                 allow_drop=set(opts["allow_drop"])), None
    except handler.IngestError as e:
        return steam_id, None, (e.code, failure_text(e, steam_id))
    except Exception as e:  # noqa: BLE001 -- see above
        return steam_id, None, ("error", failure_text(e, steam_id))


class _Backup:
    """A store that saves what a write replaces to a folder first. <folder>/<key> holds what the first
    replacement found; other contents a later try replaces go beside it as <key>.<hash of the bytes>."""

    def __init__(self, store, folder):
        self._store, self._folder = store, Path(folder)

    def __getattr__(self, name):
        return getattr(self._store, name)

    def _save(self, key, data):
        """The file written, or None when these bytes are already saved. Written aside and renamed
        into place, so a file under its final name is always whole."""
        path = self._folder / key
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            if path.read_bytes() == data:
                return None
            path = path.with_name(f"{path.name}.{hashlib.sha256(data).hexdigest()[:12]}")
            if path.exists():
                return None
        part = path.with_name(path.name + ".part")
        part.write_bytes(data)
        os.replace(part, path)
        return path

    def put(self, key, data, metadata, if_match):
        held = self._store.get(key)
        saved = None
        # Only the copy this write is conditional on: any other would not be what it replaces.
        if held is not None and held[2] == if_match:
            saved = self._save(key, held[0])
        try:
            return self._store.put(key, data, metadata, if_match)
        except handler.StoreConflict:
            if saved:  # nothing was replaced; the next try saves what is there by then
                saved.unlink()
            raise


def _measured_one(dry_run, item, backup_dir=None):
    """(slug, summary | None, error text | None); never raises."""
    steam_id, slug = item
    try:
        store = _Backup(_STORE, backup_dir) if backup_dir else _STORE
        return slug, rederive_measured(store, steam_id, slug, dry_run, redo=True), None
    except Exception as e:  # noqa: BLE001 -- the pool finishes; the failure is counted
        return slug, None, failure_text(e, steam_id)


def _relink_one(steam_id):
    try:
        return steam_id, handler.refresh_profile_links(_STORE, steam_id), None
    except Exception as e:  # noqa: BLE001 -- the pool finishes; failures are listed by the caller
        return steam_id, None, failure_text(e, steam_id)


def _players(store) -> dict[str, str]:
    """steam_id -> slug for every player with a profile."""
    players = {}
    for key in store.list("ids/"):
        got = store.get(key)
        if got:
            players[key[len("ids/"):-len(".json.gz")]] = handler._unpack(got[0])["slug"]
    return players


def failure_text(exc: Exception, steam_id: str) -> str:
    """What to print about a failed profile: never the Steam id, and for an AWS error only its code
    (its message names the object, and object keys hold the id)."""
    code = getattr(exc, "response", {}).get("Error", {}).get("Code") if hasattr(exc, "response") else None
    if code:
        return f"{type(exc).__name__} ({code})"
    message = getattr(exc, "message", None)
    if message:
        return str(message).replace(steam_id, "<id>")
    return type(exc).__name__


def _raw_logs(store, steam_id: str, wanted: set) -> dict:
    """{run start: (events, packed cleaned log)}: the fullest log of each wanted run in the player's
    raw uploads, which are only read. Kept packed, as the logs of a heavy player are large."""
    best = {}
    for _, body in handler._raw_uploads(store, steam_id):
        try:
            for line in handler.iter_upload_lines(body):
                if b'"telemetry"' not in line:
                    continue
                try:
                    data = json.loads(line, parse_constant=lambda c: None)
                    ts = data.get("start_time")
                    if ts not in wanted:
                        continue
                    log = handler.clean_telemetry(data.get("telemetry"))
                except (ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError):
                    continue
                if log and log.get("v") == 3 and len(log.get("log") or []) > best.get(ts, (0, None))[0]:
                    best[ts] = (len(log["log"]), handler._pack(log))
        except handler.IngestError:  # an upload that can't be read through gives what it gave
            continue
    return best


def _missing_floors(cleaned: dict, r: dict, rows: list) -> tuple[list, list]:
    """(missing, abandoned): the published floors the new rows lack, split. A floor is abandoned, and
    goes, only when its last attempt in the log is one derive_telemetry calls abandoned. That reading is
    not believed for a finished fight followed by another encounter with no `restart` between them: a log
    with its abandoned attempts cut out reads that way. Every other lost floor is missing, and stays."""
    lost = {row.get("floor") for row in r.get("measured") or []} - {row.get("floor") for row in rows}
    if not lost:
        return [], []
    dt = handler.measured.dt
    fights = dt.derive(cleaned, {})["fights"]
    seen = []  # per fight0, in log order as derive() counts them: has a fight1, has a restart after it
    for e in sorted(cleaned.get("log") or [], key=lambda e: e.get("q", 0)):
        kind = e.get("k")
        if kind == "fight0":
            seen.append(set())
        elif kind in ("fight1", "restart") and seen:
            seen[-1].add(kind)
    last, misread = [], set()
    for i, (f, after) in enumerate(zip(fights, fights[1:] + [None])):
        # One fight per visit to a floor: an abandoned fight followed directly by the same encounter is an
        # earlier attempt. No attempt numbers needed: older logs have none.
        if f["abandoned"] and after and after["enc"] == f["enc"]:
            continue
        if after and after["enc"] != f["enc"] and i < len(seen) and seen[i] == {"fight1"}:
            misread.add(id(f))
        last.append(f)
    gone = {node["floor"] + 1 for f, node in dt.align_fights(last, r.get("timeline") or [])
            if f["abandoned"] and id(f) not in misread}
    return sorted(lost - gone), sorted(lost & gone)


def _read_log(cleaned: dict, r: dict):
    """(rows, records, logCut) that this log gives the run."""
    cut = {}
    final = handler._final_log(cleaned, r)
    rows = handler._measured_rows(cleaned, r, strict=True, cut=cut, final=final)
    return rows, handler._slot_records(cleaned, r.get("partySlot") or 0, strict=True, timeline=r.get("timeline"),
                                        log_health=r.get("logHealth"), final=final,
                                        build=r.get("build")), cut


def rederive_measured(store, steam_id: str, slug: str, dry_run: bool = False, redo: bool = False) -> dict:
    """Re-read this profile's stored logs into its runs' per-floor numbers and records.

    Nothing is re-parsed: the fix was in how a log is turned into numbers, and a run
    whose raw copy was never kept still has its log. `redo` re-reads runs that already
    have numbers, which is what a change to the reading needs: the run's `measured` and
    `records` are then replaced by what the log now gives, and removed when it gives
    nothing (a reading that stopped counting an attempt can leave a run with no row to
    publish; the old rows must not outlive it). A log that is not an event log (the older
    per-turn summaries) is left alone. The nightly benchmark refresh regenerates the
    showcase and the OP runs file from raw uploads (its cache is keyed on the reading's
    source, benchmark._code_version), so nothing is written for them here. Returns
    {"runs": with a log, "added": runs whose numbers or records changed, "unreadable":
    logs with nothing to read, "cleared": runs that had numbers or records and now have none,
    "errors": runs whose log raised while being read (left as they were, never cleared),
    "exhausted": months whose every write try lost to an upload (left as they were)}.
    A redo drops a published floor only when its last attempt was abandoned (_missing_floors). When any
    floor would be lost, the fullest log in the player's raw uploads first replaces the stored one (handler._keep_telemetry, so only a longer one can) and the run
    is read from what is then stored ("restored"). A floor still missing keeps its published row;
    everything else is the new reading, and so are the records if any floor was removed as abandoned
    (the published ones may come from that fight), else the published ones stay. "kept" counts those runs and
    "keptRuns" maps each start time to the floors. A dry run reads the
    fuller log from memory and writes nothing. The raw uploads are read once, only if some run
    needs it, between tries at a month and not inside one.
    The player's logs are listed once (`telemetry/<id>/`), and a run with no log there is skipped without a read;
    a profile with no logs reads no month. A listing that fails raises, it is never taken as "no logs"."""
    summary = {"runs": 0, "added": 0, "unreadable": 0, "cleared": 0, "errors": 0, "exhausted": 0,
               "restored": 0, "kept": 0, "keptRuns": {}}
    raw_logs, restored = None, set()  # raw_logs: None until some run needs the uploads
    got = store.get(handler.blob_key(slug))
    doc = handler._unpack(got[0]) if got else None
    if not doc or doc.get("v", 1) < 2:
        return summary
    logs = set(store.list(f"telemetry/{steam_id}/"))
    if not logs:
        return summary
    for month in sorted(doc.get("months", {})):
        key = handler.month_key(slug, month)
        tries, counts = 0, {}
        while tries < handler.MERGE_RETRIES:
            tries += 1
            held = store.get(key)
            if held is None:
                break
            runs = handler._unpack(held[0])["runs"]
            changed, scan = False, False
            counts = dict.fromkeys(("runs", "added", "unreadable", "cleared", "errors"), 0)  # this try's
            for r in runs:
                if r.get("measured") and not redo:
                    continue
                log_key = handler.telemetry_key(steam_id, r["ts"])
                if log_key not in logs:
                    continue
                log = store.get(log_key)
                if log is None:  # deleted since the listing
                    continue
                cleaned = handler._unpack(log[0])
                if not isinstance(cleaned, dict) or cleaned.get("v") != 3:
                    continue
                counts["runs"] += 1
                summary["keptRuns"].pop(r["ts"], None)
                try:
                    rows, found, cut = _read_log(cleaned, r)
                    missing, gone = _missing_floors(cleaned, r, rows) if redo else ([], [])
                    if missing or gone:
                        if raw_logs is None:  # read the uploads outside this try, then start it again
                            scan = True
                            break
                        events, packed = raw_logs.get(r["ts"], (0, None))
                        if events > len(cleaned.get("log") or []):
                            fuller = handler._unpack(packed)
                            if not dry_run:
                                handler._keep_telemetry(store, log_key, fuller)
                                fuller = handler._unpack(store.get(log_key)[0])
                            if len(fuller.get("log") or []) >= events:
                                restored.add(r["ts"])
                            rows, found, cut = _read_log(fuller, r)
                            missing, gone = _missing_floors(fuller, r, rows)
                except handler.IngestError:
                    raise
                except Exception:  # noqa: BLE001 -- a log that could not be read must not clear what the run published
                    counts["errors"] += 1
                    continue
                if missing:
                    summary["keptRuns"][r["ts"]] = missing
                    rows = sorted(rows + [row for row in r["measured"] if row.get("floor") in missing],
                                  key=lambda row: row.get("floor"))
                    if not gone:
                        found = r.get("records")
                    if cut.get("floor") in missing:  # that floor keeps its row, so no note that it stopped there
                        cut = r.get("logCut")
                if not rows:
                    counts["unreadable"] += 1
                if not redo and not rows:
                    continue
                before = (r.get("measured"), r.get("records"), r.get("logCut"))
                for name, value in (("measured", rows), ("records", found), ("logCut", cut)):
                    if name == "records" and not redo:
                        continue  # a first fill gives numbers only; records are re-read by a redo
                    if value:
                        r[name] = value
                    else:
                        r.pop(name, None)
                if (r.get("measured"), r.get("records"), r.get("logCut")) == before:
                    continue
                if not (r.get("measured") or r.get("records")):
                    counts["cleared"] += 1
                counts["added"] += 1
                changed = True
            if scan:
                raw_logs = _raw_logs(store, steam_id, {int(k.rsplit("/", 1)[1].split(".")[0]) for k in logs})
                tries -= 1
                continue
            if not changed or dry_run:
                break
            try:
                store.put(key, handler._pack({"v": 2, "runs": runs}), {}, held[2])
                break
            except handler.StoreConflict:  # an upload wrote this month first: read it again
                continue
        else:
            summary["exhausted"] += 1  # every try lost to an upload: this month was not updated
            counts.update(added=0, cleared=0)
        if held is not None:  # the month settled: add what its last try counted
            for name, n in counts.items():
                summary[name] += n
    summary["restored"], summary["kept"] = len(restored), len(summary["keptRuns"])
    return summary


def plan_scoped(store, players: dict, targets: list, workers: int, dry_run: bool, verbose: bool) -> list:
    """The steam ids of `targets` that need a rebuild. Prints the decision line, and moves the stamp of
    every profile that can be skipped (not on a dry run). A skip whose summary changed since it was read
    is rebuilt instead, so it is never marked current over an upload that arrived after the scan."""
    old_hash, old_ids = rebuild_scope.read_sidecar(store)
    ctx = rebuild_scope.Context(run.PARSER_VERSION, handler.known_ids_digest(), handler.known_ids(), old_hash, old_ids)

    def decide(steam_id):
        try:
            return rebuild_scope.decide(store, steam_id, players.get(steam_id), ctx)
        except Exception:  # noqa: BLE001 -- what cannot be read is rebuilt (and fails loudly there if it must)
            return rebuild_scope.Decision(steam_id, players.get(steam_id), "rebuild", "stamp")

    with ThreadPoolExecutor(max_workers=workers) as pool:
        decisions = list(pool.map(decide, targets))
    todo = []
    for d in decisions:
        if d.action == "rebuild":
            todo.append(d)
            continue
        try:
            if not dry_run:
                rebuild_scope.advance(store, d, ctx)
        except handler.StoreConflict:  # an upload landed since the read: do not stamp over it
            d.action, d.reason = "rebuild", "stamp"
            todo.append(d)
    print(rebuild_scope.summary_line(decisions, run.PARSER_VERSION), flush=True)
    if verbose:
        for d in todo:
            print(f"  {d.slug or '(no slug)'}: {d.reason}")
    return [d.steam_id for d in todo]


def main():
    args = sys.argv[1:]

    def arg(name):
        return args[args.index(name) + 1] if name in args else None

    bucket = arg("--bucket")
    store = handler.S3Store(bucket, config=handler.s3_client_config()) if bucket else _dir_store(_DATA_DIR)
    dry_run = "--dry-run" in args
    strict = "--strict" in args
    if "--index" in args:
        n = handler.reindex_players(store)
        print(f"{n} index entr{'y' if n == 1 else 'ies'} given roster figures.")
        return
    # Without the game data (card_data.json and relic_data.json are ignored, so a
    # fresh worktree has neither) handler.known_ids() is empty and nothing is held:
    # every modded run would join the profiles and the site-wide stats.
    if handler.known_ids() is None:
        sys.exit("No game data: copy card_data.json and relic_data.json from the repo folder "
                 "first, or modded runs would be rebuilt into the profiles.")

    players = _players(store)
    if "--migrate" in args:
        migrated = 0
        for slug in sorted(players.values()):
            if dry_run:
                got = store.get(handler.blob_key(slug))
                todo = bool(got) and handler._unpack(got[0]).get("v", 1) < 2
            else:
                try:
                    todo = handler.migrate_profile(store, slug)
                except handler.IngestError as e:
                    print(f"  {slug}: {e.message}")
                    continue
            if todo:
                migrated += 1
                print(f"  {slug}")
        print(f"{migrated} profile(s) {'would be ' if dry_run else ''}split into month files.")
        return
    if arg("--steam-id"):
        targets = [arg("--steam-id")]
    elif arg("--slug"):
        targets = [sid for sid, slug in players.items() if slug == arg("--slug")]
        if not targets:
            sys.exit(f"No profile has the slug {arg('--slug')!r}.")
    elif "--stale" in args:
        targets = sorted(players)
    elif "--all" in args or "--scoped" in args:
        raw = {k.split("/")[1] for k in store.list("raw/") if handler.RAW_KEY_RE.match(k)}
        targets = sorted(set(players) | raw)
    else:
        sys.exit(__doc__)

    workers = max(1, int(arg("--workers") or DEFAULT_WORKERS))
    try:
        allow_drop = {int(t) for t in (arg("--allow-drop") or "").split(",") if t.strip()}
    except ValueError:
        sys.exit("--allow-drop takes start times (integers) separated by commas.")
    if allow_drop and not (arg("--steam-id") or arg("--slug")):
        sys.exit("--allow-drop needs --steam-id or --slug: name the player whose runs may go.")

    if "--measured" in args:
        # Only the logs are re-read. A run's numbers are stored on the run, so a fix to
        # how a log is read needs a re-derive, not a re-parse; and a run with no raw
        # copy still has its log.
        plan = [(sid, players[sid]) for sid in targets if sid in players]

        total = problems = restored = kept = 0
        backup = arg("--backup-dir")
        print(f"{len(plan)} profile(s) with a log, {workers} at a time.", flush=True)
        for slug, s, err in _map(functools.partial(_measured_one, dry_run, backup_dir=backup), plan, workers, bucket, store):
            if err:
                problems += 1
                print(f"  {slug}: could not be re-read ({err}); left as it was", flush=True)
                continue
            if s["runs"]:
                line = (f"  {slug}: {s['runs']} run(s) with a log, "
                        f"{s['added']} {'would get' if dry_run else 'given'} numbers")
                if s["unreadable"]:
                    line += f", {s['unreadable']} with nothing to read"
                if s["cleared"]:
                    line += f", {s['cleared']} {'would be ' if dry_run else ''}left with none"
                if s["restored"]:
                    line += f", {s['restored']} log(s) {'would be ' if dry_run else ''}restored from the uploads"
                if s["kept"]:
                    line += f", {s['kept']} with published floors kept"
                print(line, flush=True)
                for ts, floors in sorted(s["keptRuns"].items()):
                    print(f"    kept run {ts}: no log gives floor(s) {', '.join(map(str, floors))}", flush=True)
            total += s["added"]
            restored += s["restored"]
            kept += s["kept"]
            if s["errors"] or s["exhausted"]:
                problems += s["errors"] + s["exhausted"]
                print(f"  {slug}: {s['errors']} run(s) could not be read and {s['exhausted']} month(s) "
                      f"lost every write to an upload; left as they were", flush=True)
        print(f"{total} run(s) {'would be ' if dry_run else ''}updated; restored {restored}, kept {kept}.")
        if problems:
            sys.exit(f"{problems} run(s) or month(s) were not re-read; run this again.")
        return

    scoped = "--scoped" in args and "--all" not in args
    if scoped:
        targets = plan_scoped(store, players, targets, workers, dry_run, "--verbose" in args)

    opts = {"stale": "--stale" in args, "dry_run": dry_run, "strict": strict, "allow_drop": sorted(allow_drop)}

    rebuilt = failed = 0
    failed_slugs = []
    rebuilt_ids = []
    print(f"{len(targets)} candidate(s), {workers} at a time.", flush=True)
    # Players are independent and the re-parse is CPU-bound Python, so one process each, a few at
    # once (threads would not overlap it); map keeps the report in order.
    for done, (steam_id, s, err) in enumerate(
            _map(functools.partial(_rebuild_one, opts), [(t, players.get(t)) for t in targets],
                 workers, bucket, store), 1):
        slug = players.get(steam_id)
        if err:
            print(f"  [{done}/{len(targets)}] {slug or '(no slug)'}: {err[1]}", flush=True)
            if err[0] != "no_profile":
                failed += 1
                failed_slugs.append(slug or "(no slug)")
            continue
        if s is None:
            continue
        rebuilt += 1
        rebuilt_ids.append(steam_id)
        line = f"  [{done}/{len(targets)}] {s['slug']}: {s['runs']} runs ({s['fromRaw']} re-parsed, {s['noRaw']} without a raw copy)"
        if s["dropped"]:
            line += f", {s['dropped']} dropped (no longer parse, or now held)"
        if s.get("new"):
            line += ", a new profile"
        if s["held"]:
            line += f", {s['held']} still held (content or build the game data doesn't have)"
            if s.get("heldKept"):
                line += f", {s['heldKept']} of them already published and kept"
        if s.get("proposedDrops"):
            line += (f", {'would remove' if dry_run else 'removed'} published run(s) "
                     + ", ".join(str(t) for t in s["proposedDrops"]))
        if s["unreadableUploads"]:
            line += f", {s['unreadableUploads']} unreadable uploads"
        print(line, flush=True)

    if rebuilt_ids and not dry_run:
        # Second pass, as in the rebuild Lambda: the months and summaries are final, but
        # multiplayer links of ambiguous games use the clock gaps the first pass linked,
        # so only each player's links are refreshed (nothing is re-parsed).
        linked = 0
        for steam_id, s, err in _map(_relink_one, rebuilt_ids, workers, bucket, store):
            if err:
                print(f"  links {players.get(steam_id) or '(no slug)'}: {err}", flush=True)
                failed += 1
                failed_slugs.append(players.get(steam_id) or "(no slug)")
            else:
                linked += 1
        print(f"{linked} profile(s) had their multiplayer links refreshed.")

    if scoped and not dry_run and not failed:
        # Every profile now carries the current table: the next deploy compares against it.
        rebuild_scope.write_sidecar(store, handler.known_ids_digest(), handler.known_ids())
    print(f"{rebuilt} profile(s) {'would be ' if dry_run else ''}rebuilt with parser v{run.PARSER_VERSION}.")
    if rebuilt and not dry_run:
        print("Now run tools/rebuild_stats.py" + (f" --bucket {bucket}" if bucket else "") + " to recount the site stats.")
    if failed_slugs:
        print("Failed: " + ", ".join(sorted(set(failed_slugs))))
    if strict and failed:
        sys.exit(f"{failed} profile(s) could not be rebuilt.")


if __name__ == "__main__":
    main()
