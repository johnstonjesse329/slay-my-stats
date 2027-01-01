"""Run the published-number rules on gamma's data, as part of a release (release.py run).

    python tools/release_data_check.py (--all | --rules a,b,...) --expect-commit <sha> --workers N --budget SECONDS

Read only on AWS. Gamma's data was built by the code gamma serves, which must be --expect-commit before and after
the check. The download, the rules and the accepted-list format are daily_data_check.py's; nothing is written to
local_data/, no popup is shown, and the scratch folder under the S3 cache root is removed at the end.
NOT_ON_GAMMA names the rules that cannot work there.
Findings about the upload check's test account (TEST_SLUG) are left out, and each run of this tool says how many
runs the account has. --data takes gamma's data unless --live is given. --live (tools/number_check.py) says the
--data folder is a copy of the live site's data and judges it as the nightly check does: its accepted list
(tools/daily_data_check_accepted.json), every rule, no account left out, no gamma exception and each rule's full `least`.
Runs aside.json names (uploaded during the download) are left out of the findings, as the nightly does. --rebuilt
(with --live) says the copy was rebuilt after the nightly built its files, so the rules in NIGHTLY_BUILT are not run.
tools/release_data_check_accepted.json holds gamma's own
test data: {"rule", "version", "field", "reason"}, never runs or players.

With --all each rule's `least` (sized for prod's PROD_RUNS runs) is scaled to the runs gamma holds; with --rules
only a rule that checked nothing fails for it. --budget is the rules' time, the download not included.

Rows a rule could not judge do not change the exit code: the ceilings are report only (ENFORCE_CEILINGS). Every run
that judged prints "Not proven: N rows", N being all of them, and the last line carries N, so a pass never reads as
clean. An entry under "unjudged" in the accepted file holds the ceiling for one rule and reason:
{"rule", "unjudged", "rows" or "share", "reason"}. Rows over a ceiling or with no entry are listed as rows that would
fail once ceilings are enforced, and then they do fail. "unjudged" is the reason as printed (counts left out); "rows" is the
most rows allowed (a ceiling is only raised with a "raised because" field), "share" the most as a fraction of the rule's rows (checked plus not judged). Every (rule, reason) is
printed with its count, pass or fail. --data FOLDER judges data already downloaded, with no AWS at all.

An entry with "open": true is a reason still to be settled (the sources differ, or why it cannot be judged is not
traced). It may hold "rows" beside "share" and is then over only when over both. The open reasons are listed under
"Not proven". A row built before the data was rebuilt is not one of these: it fails unless excepted.

Exit codes: 0 passed; 1 a failure that is not accepted, a rule that checked too little or a rule that crashed (and,
with the ceilings enforced, a row not judged that no ceiling covers);
2 could not judge (AWS sign-in expired, the download never settled, gamma serves another commit, or the tool
itself failed); 3 ran out of time. The last line printed is a one-line summary; `failed_rules` reads it.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import daily_data_check as ddc  # noqa: E402
import run_lock  # noqa: E402

PASSED, FAILED, UNJUDGED, OUT_OF_TIME = 0, 1, 2, 3
WORDS = {PASSED: "passed", FAILED: "failed", UNJUDGED: "could not judge", OUT_OF_TIME: "ran out of time"}
ACCEPTED = ROOT / "tools" / "release_data_check_accepted.json"
NOT_ON_GAMMA = {
    "votes": "it compares the stored counters with the vote rows, and only the nightly's votes (prod's) are counted",
    "mod_pack": "gamma has no nightly refresh, so its mod pack is older than its rebuilt data: most figures cannot "
                "be judged and the rule always looks thin",
}
# With --rebuilt: these judge files only the nightly builds, which are then older than the data.
NIGHTLY_BUILT = ("fight_lines", "hall", "mod_pack", "op_runs", "showcase")
# A written exception for gamma only (this tool reads nothing else; the nightly check of prod does not use it).
# Each entry goes once its test data is deleted from gamma.
EXCEPTIONS = [{"player": "jessejustfixit", "expected": "uploader not in the run",
               "reason": "a test profile whose 735 runs were copied from another player; it is not in 79 of them"}]
# The upload check's test account has made-up runs that need not add up, so findings about it are left out, in every
# rule. A whole-site rule files its findings under "site": one is about the account only when the field starts with
# it. A rule that crashes on its data, or a finding that names it elsewhere or only in its values, still fails.
TEST_SUBJECT = re.compile(rf"^(?:players\[|runs\[|seeds |_op-runs )?{ddc.TEST_SLUG}(?![\w-])")
PROD_RUNS = 22_291  # what each rule's `least` was sized on
SHOWN = 20
SUMMARY = "release data check:"
# True makes a row not judged over its ceiling, or with no entry, fail the check. Off: the ceilings in the accepted
# file were measured on prod's data, and gamma's rebuilt data does not stay within them.
ENFORCE_CEILINGS = False


def failed_rules(output: str) -> list:
    """The rules the summary line of a run names as failed."""
    lines = [x for x in output.splitlines() if x.startswith(SUMMARY)]
    named = lines[-1].partition("; failed: ")[2] if lines else ""
    return re.findall(r"(\w+)=", named)


def served_commit(root: Path) -> str:
    import release
    return release.served_sha(root, "gamma")


def count_runs(data: Path, slug: str = "*") -> int:
    import check_published as cp
    return sum(len(cp.read_gz(path)["runs"]) for path in (data / "users").glob(f"{slug}/{cp.MONTHS}"))


def of_upload_tester(f: dict) -> bool:
    """Whether a finding is about the upload check's test account."""
    run = str(f["run"]).split(".")[0]
    return run == ddc.TEST_SLUG or run == "site" and bool(TEST_SUBJECT.match(str(f["field"])))


def reason_of(why) -> tuple:
    """(reason without its counts, rows it stands for): "why", "why (N)" (base.Rows) or a page rule's "why: N"."""
    text, rows = str(why), getattr(why, "rows", None)
    counted = re.fullmatch(r"(.*): (\d+)(?: \(.*\))?", text)
    if counted:
        text, rows = counted[1], rows or int(counted[2])
    return re.sub(r"\s*\(\d+\)", "", text), rows or 1


def load_unjudged(path: Path) -> list:
    """The written exceptions for rows not judged, per rule and reason."""
    entries = json.loads(path.read_text(encoding="utf-8")).get("unjudged", [])
    seen = set()
    for e in entries:
        rows, share = e.get("rows"), e.get("share")
        kinds = set(e) & {"rows", "share"}
        sound = {"rows": type(rows) is int and rows > 0, "share": type(share) in (int, float) and 0 < share <= 1}
        limit = (set(e) - {"raised because", "open", *kinds} == {"rule", "unjudged", "reason"}
                 and e.get("open", True) is True and all(sound[k] for k in kinds)
                 and (len(kinds) == 1 or len(kinds) == 2 and "open" in e))
        if not (limit and e["rule"] in ddc.cp.BY_NAME and e["unjudged"] and e["reason"]):
            raise ddc.Failure('an "unjudged" entry needs a known rule, an unjudged reason, a reason and one of rows '
                              'or share only (both only with "open": true)')
        if (e["rule"], e["unjudged"]) in seen:
            raise ddc.Failure(f'two "unjudged" entries for {e["rule"]}: {e["unjudged"]}')
        seen.add((e["rule"], e["unjudged"]))
    return entries


def unjudged_rows(found: list) -> Counter:
    """{(rule, reason): rows not judged}."""
    left_out = Counter()
    for f in found:
        if f["unjudged"] and not f.get("stale"):
            why, rows = reason_of(f["unjudged"])
            left_out[f["rule"], why] += rows
    return left_out


def print_not_proven(found: list, entries: list) -> int:
    """Prints how many rows were not judged, then those under open entries, biggest first; returns the count."""
    open_ = {(e["rule"], e["unjudged"]): e["reason"] for e in entries if e.get("open")}
    left_out = unjudged_rows(found)
    mine = sorted(((n, *key) for key, n in left_out.items() if key in open_), key=lambda x: (-x[0], x[1:]))
    total = sum(left_out.values())
    print(f"Not proven: {total} rows")
    for count, rule, why in mine:
        print(f"  {count}  {rule}: {why}: {open_[rule, why]}")
    return total


def judge_unjudged(found: list, checked: Counter, entries: list) -> Counter:
    """Prints every (rule, reason) not judged with its count; returns {rule: rows that fail the check}, which is
    the rows no ceiling covers when ENFORCE_CEILINGS is on and none when it is off."""
    left_out, totals, over, later = unjudged_rows(found), Counter(), Counter(), []
    failed = "FAILED, " if ENFORCE_CEILINGS else ""
    for (rule, _), count in left_out.items():
        totals[rule] += count
    for (rule, why), count in sorted(left_out.items()):
        total = checked[rule] + totals[rule]
        line = f"{rule}: {why}: {count} of {total} rows ({count / total:.2%})"
        e = next((e for e in entries if (e["rule"], e["unjudged"]) == (rule, why)), None)
        if e is None:
            said = f"{failed}not judged, no written exception, {line}"
        elif (("rows" not in e or count > e["rows"]) and ("share" not in e or count / total > e["share"])):
            limit = " and ".join(([f"{e['rows']} rows"] if "rows" in e else [])
                                 + ([f"{e['share']:.3%}"] if "share" in e else []))
            said = f"{failed}not judged, over the written ceiling of {limit}, {line}"
        else:
            print(f"not judged, excepted in writing, {line}")
            continue
        if ENFORCE_CEILINGS:
            print(said)
            over[rule] += count
        else:
            later.append(said)
    if later:
        print("These would fail once ceilings are enforced:")
        print("\n".join(later))
    return over


def set_aside(data: Path) -> set:
    """{(slug, start_time)} of the runs aside.json names: uploaded while the copy was being downloaded."""
    import check_published as cp
    try:
        held = json.loads((data / "aside.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return set()
    out = set()
    for key, starts in held.items():
        idf = data / "ids" / f"{key.split('/')[1]}.json.gz"
        slug = cp.read_gz(idf).get("slug") if idf.is_file() else None
        out |= {(slug or "no-profile", ts) for ts in starts}
    return out


def excepted(f: dict):
    """The written exception a finding falls under, or None: everything an entry names must match."""
    return next((e for e in EXCEPTIONS if str(f["run"]).split(".")[0] == e["player"]
                 and str(f["expected"]) == e["expected"]), None)


def short(value) -> str:
    text = str(value)
    return text if len(text) <= 80 else text[:77] + "..."


def main(argv: list | None = None, root: Path = ROOT, client=None, served=served_commit,
         cache_root: Path | None = None, sleep=time.sleep, deploy_lock: Path | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run the published-number rules on gamma's data")
    which = ap.add_mutually_exclusive_group(required=True)
    which.add_argument("--all", action="store_true")
    which.add_argument("--rules")
    ap.add_argument("--expect-commit", help="required unless --data is given")
    ap.add_argument("--data", type=Path, help="judge this downloaded data folder instead of gamma's bucket")
    ap.add_argument("--live", action="store_true", help="the --data folder holds live data: use the live rules")
    ap.add_argument("--rebuilt", action="store_true", help="the --live copy was rebuilt: skip the nightly files' rules")
    ap.add_argument("--workers", type=int, required=True)
    ap.add_argument("--budget", type=float, required=True)
    args = ap.parse_args(argv)
    if not (args.expect_commit or args.data):
        ap.error("--expect-commit is required")
    if args.live and not args.data:
        ap.error("--live needs --data")
    if args.rebuilt and not args.live:
        ap.error("--rebuilt needs --live")
    not_here = {} if args.live else NOT_ON_GAMMA
    if args.rebuilt:
        not_here = dict.fromkeys(NIGHTLY_BUILT, "the copy was rebuilt after the nightly built this file; "
                                                "the daily check judges it on the live site")
    began = time.monotonic()
    ran, runs, by_rule, timings, note, unproved = 0, 0, {}, Counter(), "", None
    try:
        import check_published as cp
        import deploy
        import worktree_setup
        ddc.cp = cp
        asked = set(cp.BY_NAME) if args.all else set(filter(None, args.rules.split(",")))
        unknown = asked - set(cp.BY_NAME)
        if unknown or not asked:
            raise ddc.Failure(f"no such rule: {', '.join(sorted(unknown)) or 'none was named'}")
        for name in sorted(asked & set(not_here)):
            print(f"not run{'' if args.live else ' on gamma'}, {name}: {not_here[name]}")
        names = cp.with_relied(asked - set(not_here), cp.RULES) - set(not_here)
        ran = len(names)
        entries = ddc.load_accepted(ddc.ACCEPTED if args.live else ACCEPTED)
        allowed = load_unjudged(ACCEPTED)

        def same_commit():
            seen = served(root)
            if not (seen.startswith(args.expect_commit) or args.expect_commit.startswith(seen)):
                raise ddc.Failure(f"gamma serves {seen[:7]}, not {args.expect_commit[:7]}")

        if args.data:
            checked, passed, found = cp.check(args.data, None, names, None, args.workers, args.budget)
            runs = count_runs(args.data)
            test_runs = count_runs(args.data, ddc.TEST_SLUG)
        else:
            same_commit()
            cache_root = Path(cache_root or os.environ.get("SMST_S3_CACHE")
                              or worktree_setup.main_checkout(root).parent / "smst-s3-cache")
            cache_root.mkdir(parents=True, exist_ok=True)
            lock = run_lock._Lock(cache_root / "release-data-check.lock")
            if not lock.try_take():
                raise ddc.Failure("another release data check is running")
            scratch = cache_root / "release-data-check"
            deploy_lock = deploy_lock or run_lock.lock_dir(root).parent / ddc.DEPLOY_LOCK

            def wait():
                for _ in range(ddc.WAIT_S // ddc.POLL_S):
                    if not deploy_lock.exists():
                        return
                    sleep(ddc.POLL_S)
                raise ddc.Failure("gave up waiting for a deploy to finish")

            try:
                shutil.rmtree(scratch, ignore_errors=True)  # a run that died left its folder
                wait()
                work = scratch / "data"
                checked, passed, found, _ = ddc.check(
                    ddc.Watched(client or ddc.connect(), deploy_lock), None, work, cache_root, ddc.now(), print,
                    args.workers, wait, sleep, rules=names, votes=False, budget=args.budget, timings=timings,
                    bucket=deploy.DATA_BUCKETS["gamma"], stage="gamma")
                runs = count_runs(max(work.glob("first-*")))
                test_runs = count_runs(max(work.glob("first-*")), ddc.TEST_SLUG)
                same_commit()
            finally:
                shutil.rmtree(scratch, ignore_errors=True)
                lock.drop()

        if args.live:
            aside = set_aside(args.data)
            kept = [f for f in found if (f["run"], f["ts"]) not in aside]
            if args.rebuilt:   # player_files also compares the nightly's OP tiles
                kept = [f for f in kept
                        if not (f["rule"] == "player_files" and str(f["field"]).startswith("_op-runs "))]
            if aside:
                print(f"set aside {len(aside)} runs uploaded during the download")
        else:
            kept = [f for f in found if not of_upload_tester(f)]
        if not args.live:
            print(f"written exception, gamma only, account {ddc.TEST_SLUG}: made-up uploads of the upload check: "
                  f"{test_runs} runs left out of the number checks")

        def gamma_exception(f):
            return None if args.live else excepted(f)
        over = judge_unjudged(kept, checked, allowed)
        unproven = cp.stale(kept)
        for f in unproven:
            word = "excepted in writing" if ddc.accepted(f, entries) else "FAILED"
            print(f"{word}, could not judge ({cp.STALE_WHY}), {f['rule']}: {short(f['field'])}: "
                  f"shown {short(f['published'])}, expected {short(f['expected'])}")
        unaccepted = [f for f in cp.failures(kept) if not ddc.accepted(f, entries)]
        bad = [f for f in unaccepted if not gamma_exception(f)]
        for e in EXCEPTIONS:
            skips = [f for f in unaccepted if gamma_exception(f) is e]
            if skips:
                print(f"written exception, gamma only, {e['player']}: {e['reason']}: skipped {len(skips)} failures "
                      f"of {len({(f['run'], f['ts']) for f in skips})} runs")
        scale = min(1, runs / PROD_RUNS) * 0.9 if args.all and not args.live else 1
        # A rule whose every row is excepted in writing did check: those rows are not counted as checked.
        written = {}
        for f in kept:
            ok = ddc.accepted(f, entries) or not f.get("stale") and gamma_exception(f)
            written[f["rule"]] = written.get(f["rule"], True) and bool(ok)
        empty = [rule for rule in cp.unchecked(names, checked, check_least=args.all, scale=scale)
                 if checked[rule] or not written.get(rule)]
        skipped, crashed, unfinished = ddc.not_run(checked)
        for (rule, reason), count in cp.known_mistakes(found).items():
            print(f"known mistake, not a failure: {rule}: {reason}: {count}")
        for rule, reason in ddc.gone(checked, found):
            if rule in names:
                print(f"known mistake no longer seen: {rule}: {reason}")
        for rule, reasons in skipped.items():
            print(f"skipped: {rule}: {', '.join(reasons)}")
        idle = sorted(rule for rule in skipped if rule in names and not checked[rule])
        for rule in empty:
            print(f"FAILED, checked too little: {rule}: {checked[rule]}")
        for rule, where in crashed.items():
            print(f"FAILED, could not run: {rule}: {', '.join(where)}")
        if unfinished:
            print(f"ran out of time ({args.budget:g} s), unfinished: {', '.join(unfinished)}")
        for f in sorted(bad, key=lambda f: (f["rule"], str(f["run"]), str(f["ts"]), f["field"]))[:SHOWN]:
            print(f"FAILED, {f['rule']} [{f['version']}]: run {f['run']} {f['ts']}: {short(f['field'])}: "
                  f"shown {short(f['published'])}, expected {short(f['expected'])}")
        by_rule = Counter(x[0] for x in {ddc.item(f) for f in
                                        [*bad, *(f for f in unproven if not ddc.accepted(f, entries))]})
        by_rule.update(over)
        by_rule.update({rule: 1 for rule in (*empty, *crashed) if rule not in by_rule})
        code = FAILED if by_rule else OUT_OF_TIME if unfinished else UNJUDGED if idle else PASSED
        if code == UNJUDGED:
            print(f"could not judge: skipped and checked nothing: {', '.join(idle)}")
        unproved = print_not_proven(kept, allowed)
    except KeyboardInterrupt:
        raise
    except BaseException as e:  # noqa: BLE001 - SystemExit too: anything else says nothing about the numbers
        note = ddc.describe(e)
        code = UNJUDGED
        print(f"could not judge: {note}")
    named = ", ".join(f"{rule}={count}" for rule, count in sorted(by_rule.items()))
    short_of = "" if unproved is None else f", {unproved} rows not proven"
    print(f"{SUMMARY} {WORDS[code]}{short_of}: {ran} rules, {runs} runs, {time.monotonic() - began:.0f} s "
          f"(download {timings['download']:.0f} s)" + (f"; failed: {named}" if named else ""))
    return code


if __name__ == "__main__":
    from cpu_affinity import avoid_cpu0
    avoid_cpu0()
    sys.exit(main())
