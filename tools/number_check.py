"""The local number check a number release needs before release.py run ships it to gamma.

    python tools/number_check.py [--data COPY] [--workers N] [--budget SECONDS]

Run it from the worktree holding the commit that will ship (the release worktree). It takes a copy of the live site's
stored data (read only, through the prod cache the nightly check uses, so nothing already on this PC is downloaded
again; --data copies a folder already downloaded instead, with no AWS), rebuilds that copy with this checkout's code,
runs release_data_check.py --live on it and records the verdict with a digest of the code and data inputs
in the git common dir. release.py run refuses a number release with no record, a failed one, or another digest.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import release  # noqa: E402

RECORD = "number-check.json"
UNJUDGED = "the local number check could not judge"   # a person may waive this one
PREFIXES = ("users/", "ids/", "raw/", "telemetry/", "mod/", "analytics/deploy/")


# Release and test tooling: the page rules list it only because the site build imports some of it, and it makes no figure.
ORCHESTRATION = frozenset(f"tools/{n}.py" for n in (
    "areas", "auto_queue", "auto_snapshot", "build_watch", "carry", "check_domains", "cpu_affinity", "daily_tests",
    "detach", "export_check", "intent_check", "progress", "release", "release_run", "run_lock", "run_tests",
    "select_tests", "ship", "ui_checks", "ui_closure", "upload_check"))


def makes_numbers(path: str, rules) -> bool:
    """A tracked file that can change a published figure or its check: one a rule lists in `needs`, or the checks."""
    from number_checks import registry
    if registry.irrelevant(path) or path in ORCHESTRATION:
        return False
    if registry.checks_changed(path) or path.startswith(("tools/number_check", "tools/release_data_check",
                                                         "tools/daily_data_check_accepted")):
        return True
    needs = [n for rule in rules for n in rule.needs] + [n for wanted in registry.NEEDS.values() for n in wanted]
    return any(PurePosixPath(path).full_match(n) for n in needs)


def digest(repo, ref: str, inputs: dict, folder=None) -> str:
    """The tracked files of `ref` that make or check numbers (makes_numbers), the rebuild inputs
    (parser, stats layout, log reading, known game IDs) and the ignored game data the rules read in `folder`
    (`repo` when not given)."""
    for path in (ROOT, ROOT / "tools", ROOT / "tools" / "power_curve", ROOT / "infra" / "lambda" / "ingest"):
        if str(path) not in sys.path:
            sys.path.append(str(path))
    from number_checks import registry
    tree = release.glines(repo, "ls-tree", "-r", "--full-tree", ref)
    rules = registry.all_rules()
    code = sorted(line for line in tree if makes_numbers(line.split("\t", 1)[1], rules))
    ignored = registry.ignored_hashes(folder or repo, rules)
    return hashlib.sha256(json.dumps([code, inputs, ignored], sort_keys=True).encode()).hexdigest()


def record_path(repo) -> Path:
    return release.common_dir(repo) / RECORD


def refusal(repo, tip: str, inputs: dict, folder=None) -> str:
    """Why the record does not clear `tip`, or ""."""
    try:
        saved = json.loads(record_path(repo).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "no local number check is recorded"
    if saved.get("digest") != digest(repo, tip, inputs, folder):
        return f"the local number check is stale: it judged other code or data inputs than tip {tip[:7]}"
    if saved.get("verdict") == "unchecked":
        return f"{UNJUDGED} ({saved.get('detail')})"
    if saved.get("verdict") != "passed":
        return f"the local number check FAILED ({saved.get('detail')})"
    return ""


def wanted(key: str) -> bool:
    return not key.startswith("users/_uploads/")  # upload receipts: the read role is denied them


def download(data: Path, root: Path, client=None, cache_root: Path | None = None, db=None) -> None:
    """The live site's stored data into `data`, as plain copies (the rebuild writes over them), with the listing.json
    release_data_check.py --data reads and the vote counts (votes.json) its live rules compare.

    users/, mod/, ids/ and raw/ come through the nightly check's download: uploads that arrived while it ran are
    named in aside.json and left out of raw/. Their files go to late/, which a rebuild takes back (judge)."""
    import daily_data_check as ddc
    import deploy
    import s3_cache
    import worktree_setup
    cache_root = Path(cache_root or os.environ.get("SMST_S3_CACHE")
                      or worktree_setup.main_checkout(root).parent / "smst-s3-cache")
    s3 = ddc.Counted(client or ddc.connect())
    cache = s3_cache.ObjectCache(deploy.DATA_BUCKETS["prod"], "prod", prefixes=PREFIXES, root=cache_root,
                                 s3=s3, workers=ddc.FETCHERS)
    import check_published
    ddc.cp = check_published

    def copy(source: Path, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)

    data.mkdir(parents=True, exist_ok=True)
    ddc.download(s3, cache_root, data, ddc.now(), bucket=cache.bucket, stage="prod", want=wanted, place=copy)
    for prefix in ("telemetry/", "analytics/deploy/"):   # what only the rebuild reads
        for key, path in ddc.settled(s3, cache, prefix).items():
            copy(path, data.joinpath(*key.split("/")))
    for key in json.loads((data / "aside.json").read_text(encoding="utf-8")):
        copy(cache.stage_dir / key, data / "late" / key)
    if db is None and client is None:
        db = ddc.connect_votes()
    if db is not None:
        ddc.write_votes(db, data, print)


def rebuild_inputs(root: Path) -> dict:
    import release_run
    return release_run.rebuild_inputs(root)


def marker_of(data: Path) -> dict | None:
    """The rebuild marker copied with the data; None (rebuild and re-read everything) when there is none."""
    import deploy
    try:
        value = json.loads(data.joinpath(*deploy.PROFILE_REBUILD_KEY.split("/")).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def steps(data: Path, workers: int, budget: float, previous: dict | None, inputs: dict) -> list[tuple]:
    """The passes deploy.py's rebuild would run for this marker, in its order, then the published-number rules.
    After any pass the nightly-built files are older than the copy, so the rules that judge them are told."""
    at = ("--data-dir", str(data))
    out = []
    if previous != inputs:
        changed = [key for key in inputs if previous is None or previous.get(key) != inputs[key]]
        rolled_back = previous is not None and bool(previous.get("rolled_back"))
        if rolled_back or changed not in (["derivation"], ["stats_layout"]):
            mode = "--scoped" if previous is not None and not rolled_back else "--all"
            out.append(("rebuild_profiles.py", mode, "--strict", *at, "--workers", str(workers)))
        if "derivation" in changed:
            out.append(("rebuild_profiles.py", "--measured", "--all", *at, "--workers", str(workers)))
        out.append(("rebuild_stats.py", *at))
    rebuilt = ("--rebuilt",) if out else ()
    return out + [("release_data_check.py", "--all", "--live", *rebuilt, "--data", str(data), "--workers",
                   str(workers), "--budget", str(budget))]


def main(argv=None, root: Path = ROOT, run=subprocess.call, inputs=rebuild_inputs, fetch=download) -> int:
    ap = argparse.ArgumentParser(description="The local number check before a number release goes to gamma")
    ap.add_argument("--data", type=Path, help="copy this downloaded copy of the live data instead of reading the bucket")
    ap.add_argument("--workers", type=int, default=5)
    ap.add_argument("--budget", type=float, default=3600)
    args = ap.parse_args(argv)
    if release.gout(root, "status", "--porcelain", "--untracked-files=no"):
        print(f"number check: {root} has uncommitted changes; the check judges a commit.")
        return 2
    tip = release.rev(root, "HEAD")
    now = inputs(root)
    want = digest(root, tip, now)
    scratch = (root / "local_data" / "number-check").resolve()
    given = args.data and args.data.resolve()
    if given and (given.is_relative_to(scratch) or scratch.is_relative_to(given)):
        print(f"number check: --data must not overlap {scratch}, where the check works.")
        return 2
    record = record_path(root)
    record.unlink(missing_ok=True)  # a run that dies leaves no pass behind
    scratch.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="run-", dir=scratch))
    try:
        data = work / "data"
        if args.data:
            shutil.copytree(args.data, data)
        else:
            fetch(data, root)
        verdict, detail = judge(data, args, root, run, now)
        record.write_text(json.dumps({"tip": tip, "digest": want, "verdict": verdict, "detail": detail}),
                          encoding="utf-8")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"number check {verdict} for {tip[:7]}: {detail}")
    return 0 if verdict == "passed" else 1


def judge(data: Path, args, root: Path, run, now: dict) -> tuple[str, str]:
    verdict, detail = "passed", "every step exited 0"
    todo = steps(data, args.workers, args.budget, marker_of(data), now)
    late = data / "late"
    if len(todo) > 1 and late.is_dir():   # a rebuild must see every upload, or it would drop a published run
        shutil.copytree(late, data, dirs_exist_ok=True)
    for name, *rest in todo:
        print(f"number check: {name} {' '.join(rest)}", flush=True)
        rc = run([sys.executable, str(root / "tools" / name), *rest], cwd=root)
        if rc:
            # release_data_check.py: 2 could not judge, 3 ran out of time
            unjudged = name == "release_data_check.py" and rc in (2, 3)
            verdict, detail = "unchecked" if unjudged else "failed", f"{name} exit {rc}"
            break
    return verdict, detail


if __name__ == "__main__":
    sys.exit(main())
