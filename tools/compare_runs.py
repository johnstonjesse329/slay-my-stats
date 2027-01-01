"""
tools/compare_runs.py -- every stored run record against what this code rebuilds from the raw uploads.

    python tools/compare_runs.py --data FOLDER [--out FILE] [--workers 1]

--out also records what the comparison covered, for tools/patch_runs.py: a digest of the parser code and
game data, per player the hash of each raw upload read with the start times it names, and the hash of
each stored record.

FOLDER is a copy of the data store. Every player with a profile is rebuilt with handler.rebuild_profile,
with its writes kept in memory: nothing is written to the copy or to AWS. --out gets the
runs that changed, are missing or were added: slug, start time, field names, old and new values.
Runs a rebuild leaves as stored are not compared and are counted on their own line: held (unknown content
or build), guarded (the parser refuses the raw copy) and noRaw (no raw upload).

Exit 0: nothing differs. 1: something differs, a held run has a stored record (heldKept), or a run is guarded. 2: a player failed to rebuild,
a worker died, nothing could be read, or this checkout lacks the gitignored game data
(tools/worktree_setup.py copies it).
"""
from __future__ import annotations

import argparse
import contextlib
import functools
import hashlib
import io
import itertools
import json
import re
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(_ROOT / "tools"), str(_ROOT / "infra" / "lambda" / "ingest"), str(_ROOT)]

import cpu_affinity  # noqa: E402
import deploy  # noqa: E402
import handler  # noqa: E402
import rebuild_profiles  # noqa: E402
import worktree_setup  # noqa: E402

_STEAM_ID = re.compile(r"7656119\d{10}")
# A superset of the runs an upload holds is safe: it only means the upload is replayed when it need not be.
_START = re.compile(rb'"start_time"\s*:\s*"?(\d+)')


def code_digest(root: Path = _ROOT) -> str:
    """One hash over the code and game data a replay reads."""
    ingest = root / "infra" / "lambda" / "ingest"
    files = [*root.glob("*.py"), *root.glob("*.json"), *ingest.glob("*.py"), *ingest.glob("*.json")]
    for d in deploy.GAME_DATA_DIRS:
        files += (root / d).glob("*.json")
    out = hashlib.sha256()
    for path in sorted(files, key=lambda p: p.relative_to(root).as_posix()):
        out.update(f"{path.relative_to(root).as_posix()}\0".encode())
        out.update(hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).digest())
    return out.hexdigest()


def upload_starts(body: bytes) -> list[int]:
    """The start times a raw upload names; [] when it cannot be read."""
    try:
        found = set()
        for line in handler.iter_upload_lines(body):
            found.update(int(t) for t in _START.findall(line.encode() if isinstance(line, str) else line))
        return sorted(found)
    except handler.IngestError:
        return []


def record_hash(record) -> str | None:
    if record is None:
        return None
    return hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()


class Overlay:
    """A DirStore that is only read: writes and deletes stay in memory, with the store's if_match rule."""

    def __init__(self, base):
        self.base, self.written, self.gone, self._tags = base, {}, set(), itertools.count()

    def get(self, key):
        if key in self.gone:
            return None
        return self.written[key] if key in self.written else self.base.get(key)

    def etag(self, key):
        if key in self.gone:
            return None
        return self.written[key][2] if key in self.written else self.base.etag(key)

    def put(self, key, data, metadata, if_match):
        if self.etag(key) != if_match:
            raise handler.StoreConflict()
        self.written[key] = (data, time.time(), f"memory-{next(self._tags)}", metadata)
        self.gone.discard(key)

    def delete(self, key, if_match=None):
        if if_match is not None and self.etag(key) != if_match:
            raise handler.StoreConflict()
        self.written.pop(key, None)
        self.gone.add(key)

    def list_modified(self, prefix):
        found = dict(self.base.list_modified(prefix))
        found.update((k, v[1]) for k, v in self.written.items() if k.startswith(prefix))
        return [(k, when) for k, when in sorted(found.items()) if k not in self.gone]

    def list(self, prefix):
        return [key for key, _ in self.list_modified(prefix)]


def _runs(store, slug: str) -> dict:
    """{start time: [stored run records]} of a profile; empty without one."""
    got = store.get(handler.blob_key(slug))
    if not got:
        return {}
    doc = handler._unpack(got[0])
    out = {}
    for _, runs in handler.stored_months(store, slug, doc):
        for r in runs:
            out.setdefault(r["ts"], []).append(r)
    return out


def _same(a: dict, b: dict, field: str) -> bool:
    """As JSON, so 1, 1.0 and true differ, and a missing field is not a null one."""
    return (field in a) == (field in b) and json.dumps(a.get(field), sort_keys=True) == json.dumps(
        b.get(field), sort_keys=True)


def differences(slug: str, old: dict, new: dict) -> list[dict]:
    """Records sharing a start time are matched one to one, so a duplicate can't hide another."""
    out = []
    for ts in sorted(old.keys() | new.keys()):
        unmatched, rest = [], list(new.get(ts, []))
        for record in old.get(ts, []):
            text = json.dumps(record, sort_keys=True)
            same = next((i for i, r in enumerate(rest) if json.dumps(r, sort_keys=True) == text), None)
            if same is None:
                unmatched.append(record)
            else:
                rest.pop(same)
        for a, b in itertools.zip_longest(unmatched, rest):
            change = "added" if a is None else "missing" if b is None else "changed"
            a, b = a or {}, b or {}
            fields = [f for f in sorted(a.keys() | b.keys()) if change != "changed" or not _same(a, b, f)]
            out.append({"slug": slug, "ts": ts, "change": change, "fields": fields,
                        "old": {f: a[f] for f in fields if f in a}, "new": {f: b[f] for f in fields if f in b}})
    return out


def redacted(value):
    """value with Steam IDs replaced, in keys, strings and numbers, so it still serializes as JSON."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            key = base = _STEAM_ID.sub("<id>", k)
            n = 1
            while key in out:  # two IDs as keys both become <id>
                n += 1
                key = f"{base}#{n}"
            out[key] = redacted(v)
        return out
    if isinstance(value, list):
        return [redacted(v) for v in value]
    if isinstance(value, str):
        return _STEAM_ID.sub("<id>", value)
    if isinstance(value, int) and _STEAM_ID.fullmatch(str(value)):
        return "<id>"
    return value


def missing_inputs(root: Path) -> list[str]:
    """The ignored game data root lacks. Without it a rebuild differs from the stored runs for no real reason."""
    return worktree_setup.missing_data(root) + [
        f"{d}/*.json" for d in deploy.GAME_DATA_DIRS if not any((root / d).glob("*.json"))]


def compare_player(data: str, item: tuple[str, str]) -> tuple[str, int, list, str | None, dict, dict]:
    """(slug, stored runs, differences, failure, runs not compared) of one player, then what was covered. The failure names the error type and code only:
    a message or the handler's own printing can hold a Steam ID."""
    steam_id, slug = item
    guarded, parsed, real = set(), set(), handler.spool_upload
    uploads, records = {}, {}

    def spy(body, sid, spool, *args, **kwargs):  # the rebuild's summary doesn't count guarded runs
        try:
            uploads[hashlib.sha256(body).hexdigest()] = upload_starts(body)
            return real(body, sid, spool, *args, **kwargs)
        finally:
            parsed.update(spool.ts)
            guarded.update(kwargs.get("guarded") or ())

    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            base = handler.DirStore(data)
            store = Overlay(base)
            old = _runs(base, slug)
            records = {str(ts): sorted(map(record_hash, rs)) for ts, rs in old.items()}
            # Every stored run may go, so one that crashes the parser lists as missing, not as a failed player.
            with mock.patch.object(handler, "spool_upload", spy):
                summary = handler.rebuild_profile(store, steam_id, lookup_name=lambda _: "player",
                                                  allow_drop=set(old))
            kept = {k: summary.get(k, 0) for k in ("held", "heldKept", "noRaw")}
            kept["guarded"] = len(guarded - parsed)
            return slug, sum(map(len, old.values())), differences(slug, old, _runs(store, slug)), None, kept, {"uploads": uploads, "records": records}
    except Exception as e:  # noqa: BLE001 -- counted and reported; the other players still run
        return slug, 0, [], f"{type(e).__name__} {getattr(e, 'code', '')}".strip(), {}, {}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data", type=Path, required=True, help="folder copy of the data store")
    p.add_argument("--out", type=Path, help="JSON of the runs that differ and what was covered")
    p.add_argument("--workers", type=int, default=1)
    args = p.parse_args(argv)
    if args.out and args.out.resolve().is_relative_to(args.data.resolve()):
        p.error("--out must be outside --data")
    missing = missing_inputs(_ROOT)
    if missing:
        print(f"Cannot compare: game data missing from this checkout: {', '.join(missing)}. "
              "Run python tools/worktree_setup.py; copy game_builds/ from the repo folder.")
        return 2
    cpu_affinity.avoid_cpu0()
    try:
        players = sorted(rebuild_profiles._players(handler.DirStore(args.data)).items(), key=lambda x: x[1])
    except Exception as e:  # noqa: BLE001 -- the type only: a key holds a Steam ID
        print(f"Cannot compare: the player list could not be read ({type(e).__name__})")
        return 2
    if not players:
        print("Cannot compare: no player with a profile under --data")
        return 2
    code = code_digest()  # before the replay: a file changed during it must not vouch for the result
    one = functools.partial(compare_player, str(args.data))
    if args.workers > 1:
        try:
            with ProcessPoolExecutor(max_workers=args.workers) as pool:
                results = list(pool.map(one, players))
        except Exception as e:  # noqa: BLE001 -- a dead worker: the type only
            print(f"Cannot compare: a worker failed ({type(e).__name__})")
            return 2
    else:
        results = [one(item) for item in players]
    found = [d for r in results for d in r[2]]
    failed = [(r[0], r[3]) for r in results if r[3]]
    kept = Counter()
    for r in results:
        kept.update(r[4])
    for slug, why in failed:
        print(f"rebuild failed: {slug}: {why}", file=sys.stderr)
    if args.out:
        args.out.write_text(json.dumps({"code": code, "failed": [slug for slug, _ in failed],
                                        "covered": {r[0]: r[5] for r in results if r[5]},
                                        "differences": redacted(found)}), encoding="utf-8")
    kinds = Counter(d["change"] for d in found)
    fields = Counter(f for d in found if d["change"] == "changed" for f in d["fields"])
    print(f"players {len(players)}, failed {len(failed)}, runs {sum(r[1] for r in results)}, "
          f"changed {kinds['changed']}, missing {kinds['missing']}, added {kinds['added']}; fields: "
          + (", ".join(f"{f} {n}" for f, n in sorted(fields.items())) or "none"))
    print(f"not compared: held {kept['held']} (stored records kept {kept['heldKept']}), "
          f"guarded {kept['guarded']}, noRaw {kept['noRaw']}")
    return 2 if failed else 1 if found or kept["heldKept"] or kept["guarded"] else 0


if __name__ == "__main__":
    sys.exit(main())
