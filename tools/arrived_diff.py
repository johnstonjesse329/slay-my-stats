"""
tools/arrived_diff.py -- which stored runs show "arrived" differently than at another commit.

    python tools/arrived_diff.py <data folder> [base ref, default origin/main]

Reads every stored run that has an event log twice, with measured.py as it is here and as it was at the base
ref, and prints slug, ts and floor of each row whose "arrived" differs (before -> after, "none" when the row
has none), then the count of changed runs. The data folder is laid out like the data store. Writes nothing.
"""

import subprocess
import sys
import types
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / p) for p in (".", "tools", "tools/power_curve", "infra/lambda/ingest")]
import check_published as cp
import handler
import measured

SOURCE = "infra/lambda/ingest/measured.py"


def _at(ref):
    old = types.ModuleType("measured_base")
    old.__file__ = measured.__file__
    exec(compile(subprocess.check_output(["git", "-C", str(ROOT), "show", f"{ref}:{SOURCE}"]), ref, "exec"),
         old.__dict__)
    return old.measured


def _arrived(read, log, pub):
    measured.measured = read
    return {row["floor"]: row.get("arrived", "none") for row in handler.log_figures(log, pub)[0]}


def _player(job):
    data, ref, account, slug = job
    new, old = measured.measured, _at(ref)
    pubs = dict(cp.published_runs(data, slug))
    logs = cp.raw_runs(data, account, pubs.keys())[1]
    read, errors, changed = 0, [], []
    for ts, uploads in sorted(logs.items()):
        good = [(d, log) for d, log in uploads if not cp.why_unpublishable(d)]
        if not good:
            continue
        packed = good[max(range(len(good)), key=lambda i: (good[i][1].events, i))][1]
        read += 1
        log = {"v": 3, "log": packed.unpack()}
        try:
            a, b = _arrived(old, log, pubs[ts]), _arrived(new, log, pubs[ts])
        except Exception as e:
            errors.append(f"{slug} {ts}: {type(e).__name__}")
            continue
        finally:
            measured.measured = new
        changed += [(slug, ts, floor, a.get(floor, "no row"), b.get(floor, "no row"))
                    for floor in sorted(a.keys() | b.keys()) if a.get(floor, "no row") != b.get(floor, "no row")]
    return read, errors, changed


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args or not Path(args[0]).is_dir():
        sys.exit(__doc__)
    data, ref = Path(args[0]), args[1] if len(args) > 1 else "origin/main"
    jobs = [(data, ref, account, slug) for account, slug in cp.players(data) if account and slug]
    with ProcessPoolExecutor(8) as pool:
        results = list(pool.map(_player, jobs))
    changed = [row for _, _, rows in results for row in rows]
    for slug, ts, floor, before, after in changed:
        print(f"{slug}/{ts}/f{floor} {before} -> {after}")
    errors = [e for _, found, _ in results for e in found]
    for e in errors:
        print("could not read", e)
    print(f"{len({row[:2] for row in changed})} of {sum(r[0] for r in results)} runs with logs change "
          f"against {ref}; {len(errors)} could not be read.")


if __name__ == "__main__":
    main()
