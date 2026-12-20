"""Parallel test runner: one pytest process per test file, bounded in time.

Discovers infra/tests/test_*.py, tools/test_*.py and tools/power_curve/test_*.py
(tools/browser_checks is excluded by its own conftest), runs each file in its own
pytest process on a thread pool, and prints a table of results. Counts come from
each process's JUnit XML, never from parsing text.

Time limits: every file has a cap (--cap, default 120 s) and the whole run has a
wall-clock deadline (--deadline, default 270 s, under the five-minute rule). On
either limit the whole process tree is killed and the file is reported TIMEOUT
(or NOT RUN if it never started). Nothing is skipped silently; any such file
makes the exit code non-zero.

Sharding: tools/test_timings.json maps file -> seconds from the last complete run
(refreshed by --update-timings). A file recorded above --shard-over (default 30 s)
is collected with --collect-only, grouped by class (module-level functions form one
group), and the groups are bin-packed by test count into shards of about
--shard-target seconds. Each shard is its own pytest process under the same cap,
deadline and tree-kill rules; results merge back under the file (secs = longest
shard). A shard that times out makes the file TIMEOUT. A file with no entry runs
whole. Slowest units are scheduled first.

EXPECTED_EMPTY lists browser-script files named test_*.py that hold no pytest
tests; they report "EMPTY (expected)" and do not fail the run.

Baseline: tools/test_baseline_failures.json maps a test id (or a file with a
collection error) to {"reason": <normalized first line of the error>}, optionally
with "reasons": [..] for a test that fails with more than one signature. A failure
is "known" only when the id matches and its reason equals "reason" or is in "reasons";
any other reason is a NEW failure. --update-baseline keeps existing reasons and adds
a new signature of a known test to "reasons" (printing a line); it never drops one. TIMEOUT, NOT RUN, crashes, empty collections and
collection errors can never be baselined: --update-baseline refuses a run that has
one (naming the file), and a collect-error key in the baseline file is ignored. The file ships as {}: the owner generates the real one with
--update-baseline after other fixes land.

Exit code 0 only when there are no new failures and nothing timed out or was
left unrun.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DEFAULT_BASELINE = Path(__file__).resolve().parent / "test_baseline_failures.json"
DEFAULT_TIMINGS = Path(__file__).resolve().parent / "test_timings.json"
# Browser scripts that match test_*.py but define no pytest tests (checked: no
# "def test_", "class Test" or unittest in them). Add a path here only after the
# same check; anything else that collects nothing is still a failure.
EXPECTED_EMPTY = (
    "tools/test_chart_roster.py",
    "tools/test_default_view_shows_all_runs.py",
    "tools/test_feedback_browser.py",
    "tools/test_help_gem.py",
    "tools/test_help_hover.py",
    "tools/test_keep_share_chart.py",
    "tools/test_profile_filters.py",
    "tools/test_range_select.py",
    "tools/test_roster.py",
    "tools/test_synergy_explorer.py",
    "tools/test_synergy_precision_browser.py",
    "tools/test_tooltip_focus.py",
    "tools/test_whatif.py",
)
PATTERNS = ("infra/tests/test_*.py", "tools/test_*.py", "tools/power_curve/test_*.py")


def discover(root: Path) -> list[Path]:
    found: set[Path] = set()
    for pat in PATTERNS:
        found.update(p for p in root.glob(pat) if p.is_file())
    return sorted(found)


def kill_tree(proc: subprocess.Popen) -> None:
    """Kill a process and everything it spawned."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                       capture_output=True, check=False)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


def normalize_reason(text: str) -> str:
    """First line of an error, with volatile parts (addresses, paths, numbers) masked."""
    line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    line = re.sub(r"0x[0-9a-fA-F]+", "0xADDR", line)
    line = re.sub(r"[A-Za-z]:[\\/][^\s'\"]*|/[\w.\-]+(?:/[\w.\-]+)+", "<path>", line)
    line = re.sub(r"\d+(\.\d+)?", "N", line)
    return re.sub(r"\s+", " ", line).strip()[:300]


def parse_junit(xml_path: Path, rel: str) -> dict | None:
    """Return counts and failures from a JUnit file, or None if unreadable."""
    try:
        tree = ET.parse(xml_path)
    except (ET.ParseError, OSError):
        return None
    res = {"collected": 0, "passed": 0, "failed": 0, "skipped": 0, "errors": 0,
           "failures": {}, "collect_error": False, "collect_keys": []}
    for case in tree.getroot().iter("testcase"):
        cname, name = case.get("classname", ""), case.get("name", "")
        bad = case.find("failure")
        err = case.find("error")
        skip = case.find("skipped")
        node = bad if bad is not None else err
        if node is not None and (not cname or name.endswith(".py")) and err is not None:
            # a collection error: reported against the file, not a test
            res["errors"] += 1
            res["collect_error"] = True
            res["collect_keys"].append(rel)
            res["failures"][rel] = normalize_reason(node.get("message") or node.text or "")
            continue
        res["collected"] += 1
        if node is not None:
            key = f"{cname}::{name}"
            res["failed" if bad is not None else "errors"] += 1
            res["failures"][key] = normalize_reason(node.get("message") or node.text or "")
        elif skip is not None:
            res["skipped"] += 1
        else:
            res["passed"] += 1
    return res


def run_file(path: Path, root: Path, tmp: Path, idx: int, cap: float,
             deadline_at: float, targets: list[str] | None = None,
             rel: str | None = None) -> dict:
    """Run one pytest process: the whole file, or just the given node ids."""
    rel = rel or path.relative_to(root).as_posix()
    out = {"file": rel, "collected": 0, "passed": 0, "failed": 0, "skipped": 0,
           "errors": 0, "secs": 0.0, "status": "", "failures": {}, "collect_keys": []}
    remaining = deadline_at - time.monotonic()
    if remaining <= 0:
        out["status"] = "NOT RUN"
        return out
    xml_path = tmp / f"{idx}.xml"
    log_path = tmp / f"{idx}.log"
    if targets:
        # node ids go through an args file (one per line): a big shard would pass the
        # Windows 32,767-character command-line limit
        args_path = tmp / f"{idx}.args"
        args_path.write_text("\n".join(targets) + "\n", encoding="utf-8")
        selection = [f"@{args_path}"]
    else:
        selection = [str(path)]
    cmd = [sys.executable, "-m", "pytest", *selection, "-q", "-p", "no:cacheprovider",
           f"--junitxml={xml_path}", f"--basetemp={tmp / f'bt{idx}'}",
           "-o", "junit_family=xunit2"]
    kw = {"start_new_session": True} if os.name != "nt" else {}
    start = time.monotonic()
    with open(log_path, "wb") as log:
        try:
            proc = subprocess.Popen(cmd, cwd=root, stdout=log, stderr=subprocess.STDOUT, **kw)
        except OSError as e:
            out["status"] = "CRASH"
            out["detail"] = f"could not start pytest: {e}"
            return out
        try:
            rc = proc.wait(timeout=min(cap, remaining))
        except subprocess.TimeoutExpired:
            kill_tree(proc)
            proc.wait()
            out["secs"] = time.monotonic() - start
            out["status"] = "TIMEOUT"
            return out
    out["secs"] = time.monotonic() - start
    parsed = parse_junit(xml_path, rel) if xml_path.exists() else None
    if rc == 5:
        out["status"] = "EMPTY"
    elif parsed is None or (rc not in (0, 1) and not (rc == 2 and parsed["collect_error"])):
        out["status"] = "CRASH"
        tail = log_path.read_text(errors="replace").splitlines()[-5:]
        out["detail"] = " | ".join(tail)
    else:
        out.update({k: parsed[k] for k in ("collected", "passed", "failed", "skipped", "errors", "failures", "collect_keys")})
        if parsed["collected"] == 0 and not parsed["collect_error"]:
            out["status"] = "EMPTY"
        elif parsed["collect_error"]:
            out["status"] = "COLLECT ERROR"
        else:
            out["status"] = "OK" if rc == 0 else "FAILED"
    return out


def plan_shards(path: Path, root: Path, secs: float, target: float, cap: float) -> list[list[str]]:
    """Split a slow file into node-id lists, one per shard; [] means run it whole."""
    rel = path.relative_to(root).as_posix()
    cmd = [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", str(path)]
    kw = {"start_new_session": True} if os.name != "nt" else {}
    proc = subprocess.Popen(cmd, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, errors="replace", **kw)
    try:
        text, _ = proc.communicate(timeout=min(cap, 60))
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        proc.communicate()
        return []
    groups: dict[str, list[str]] = {}
    for line in text.splitlines():
        line = line.strip()
        parts = line.split("::")
        if len(parts) < 2 or not parts[0].endswith(".py"):
            continue
        groups.setdefault(parts[1] if len(parts) > 2 else "", []).append(line)
    total = sum(len(v) for v in groups.values())
    units: list[list[str]] = []
    for ids in groups.values():
        k = math.ceil(secs * len(ids) / total / target) if total else 1
        if k > 1:
            # a class over the target: split its tests across shards (each shard runs
            # the class's own setUpClass itself)
            k = min(k, len(ids))
            units += [ids[i::k] for i in range(k)]
        else:
            units.append(ids)
    n = min(len(units), max(1, math.ceil(secs / target)))
    if n < 2:
        return []
    bins: list[list[str]] = [[] for _ in range(n)]
    for ids in sorted(units, key=len, reverse=True):
        min(bins, key=len).extend(ids)
    return [b for b in bins if b]


def merge_shards(rel: str, parts: list[dict]) -> dict:
    out = {"file": rel, "collected": 0, "passed": 0, "failed": 0, "skipped": 0,
           "errors": 0, "secs": max(p["secs"] for p in parts), "failures": {},
           "total_secs": sum(p["secs"] for p in parts), "shards": len(parts),
           "collect_keys": []}
    for p in parts:
        for k in ("collected", "passed", "failed", "skipped", "errors"):
            out[k] += p[k]
        out["failures"].update(p["failures"])
        out["collect_keys"] += p.get("collect_keys", [])
    statuses = {p["status"] for p in parts}
    for st in ("TIMEOUT", "NOT RUN", "CRASH", "COLLECT ERROR", "FAILED", "EMPTY"):
        if st in statuses:
            out["status"] = st
            break
    else:
        out["status"] = "OK"
    details = [p["detail"] for p in parts if p.get("detail")]
    if details:
        out["detail"] = " | ".join(details)
    return out


def dotted(rel: str) -> str:
    return rel[:-3].replace("/", ".")


def entry_reasons(entry: dict | None) -> list[str]:
    """Every signature a baseline entry accepts: "reason" plus the "reasons" list."""
    if not entry:
        return []
    out = [entry["reason"]] if entry.get("reason") else []
    out += [r for r in entry.get("reasons", []) if r not in out]
    return out


def classify(results: list[dict], baseline: dict, use_baseline: bool):
    new, known, stale = [], [], []
    seen_fail: set[str] = set()
    for r in results:
        for key, reason in r["failures"].items():
            seen_fail.add(key)
            # a collection error is never known, even if a baseline names it
            entry = (baseline.get(key) if use_baseline and key not in r.get("collect_keys", ())
                     else None)
            if entry is not None and reason in entry_reasons(entry):
                known.append(key)
            else:
                new.append((key, reason, " | ".join(entry_reasons(entry)) if entry else None))
    ran = {r["file"] for r in results if r["status"] in ("OK", "FAILED", "COLLECT ERROR")}
    ran_mods = {dotted(f) for f in ran}
    for key in baseline:
        if key in seen_fail:
            continue
        file_part = key.split("::")[0]
        if file_part in ran or any(file_part == m or file_part.startswith(m + ".") for m in ran_mods):
            stale.append(key)
    return new, known, stale


def check_pytest_version() -> None:
    """@file arguments need pytest 8.2+; fail clearly instead of mis-reading ids."""
    import pytest
    nums = re.match(r"(\d+)\.(\d+)", pytest.__version__)
    if not nums or (int(nums[1]), int(nums[2])) < (8, 2):
        raise SystemExit(f"ERROR: run_tests.py needs pytest 8.2 or newer (found {pytest.__version__}).")


def check_python() -> None:
    venv = REPO / "infra" / ".venv"
    exe = Path(sys.executable).resolve()
    try:
        exe.relative_to(venv.resolve())
    except ValueError:
        print(f"WARNING: running under {exe}, not the repo venv ({venv}). "
              "Results may differ from the real suite.", file=sys.stderr)


def collect_check(files: list[Path], root: Path, cap: float) -> int | None:
    cmd = [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
           *[str(f) for f in files]]
    kw = {"start_new_session": True} if os.name != "nt" else {}
    proc = subprocess.Popen(cmd, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, errors="replace", **kw)
    try:
        text, _ = proc.communicate(timeout=cap)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        proc.communicate()
        return None
    m = re.search(r"(\d+) tests? collected", text)
    return int(m.group(1)) if m else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Parallel per-file pytest runner")
    ap.add_argument("--files", nargs="+", help="run only these files")
    ap.add_argument("--workers", type=int, default=min(os.cpu_count() or 1, 12))
    ap.add_argument("--cap", type=float, default=120, help="per-file seconds")
    ap.add_argument("--deadline", type=float, default=270, help="whole-run seconds")
    ap.add_argument("--shard-over", type=float, default=30,
                    help="shard files recorded above this many seconds")
    ap.add_argument("--shard-target", type=float, default=35, help="target seconds per shard")
    ap.add_argument("--update-timings", action="store_true",
                    help="after a complete run, rewrite tools/test_timings.json")
    ap.add_argument("--timings", default=str(DEFAULT_TIMINGS), help=argparse.SUPPRESS)
    ap.add_argument("--no-baseline", action="store_true")
    ap.add_argument("--update-baseline", action="store_true")
    ap.add_argument("--collect-check", action="store_true",
                    help="also run pytest --collect-only once and compare totals")
    ap.add_argument("--root", default=str(REPO), help=argparse.SUPPRESS)
    ap.add_argument("--baseline", default=str(DEFAULT_BASELINE), help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    root = Path(a.root).resolve()
    baseline_path = Path(a.baseline)
    check_python()
    check_pytest_version()
    if (a.update_baseline or a.update_timings) and (a.files or a.no_baseline):
        print("REFUSED: --update-baseline/--update-timings need a complete, unfiltered run "
              "(no --files, no --no-baseline).", file=sys.stderr)
        return 2

    discovered = discover(root)
    files = discovered
    if a.files:
        want = {Path(f).resolve() for f in a.files}
        files = [p for p in discovered if p.resolve() in want]
        missing = want - {p.resolve() for p in files}
        if missing:
            print("ERROR: not test files the runner discovers: "
                  + ", ".join(str(m) for m in sorted(missing)), file=sys.stderr)
            return 2

    baseline = {}
    if baseline_path.exists() and not a.no_baseline:
        baseline = json.loads(baseline_path.read_text(encoding="utf-8") or "{}")

    scratch_parent = root / "local_data"
    scratch_parent.mkdir(exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="run_tests_", dir=scratch_parent))
    t0 = time.monotonic()
    deadline_at = t0 + a.deadline
    try:
        tpath = Path(a.timings)
        timings = json.loads(tpath.read_text(encoding="utf-8") or "{}") if tpath.exists() else {}
        rel_of = {f: f.relative_to(root).as_posix() for f in files}
        slow = [f for f in files if timings.get(rel_of[f], 0) > a.shard_over]
        with ThreadPoolExecutor(max_workers=max(1, a.workers)) as pool:
            plans = {f: pool.submit(plan_shards, f, root, timings[rel_of[f]], a.shard_target, a.cap)
                     for f in slow}
            units = []  # (expected secs, file, targets or None)
            for f in files:
                shards = plans[f].result() if f in plans else []
                if shards:
                    units += [(timings[rel_of[f]] / len(shards), f, sh) for sh in shards]
                else:
                    units.append((timings.get(rel_of[f], 0), f, None))
            units.sort(key=lambda u: -u[0])
            futs = [(f, pool.submit(run_file, f, root, tmp, i, a.cap, deadline_at, sh, rel_of[f]))
                    for i, (_, f, sh) in enumerate(units)]
            by_file: dict[Path, list[dict]] = {}
            for f, fut in futs:
                by_file.setdefault(f, []).append(fut.result())
        results = []
        for f in files:
            parts = by_file[f]
            results.append(parts[0] if len(parts) == 1 else merge_shards(rel_of[f], parts))
        coll = collect_check(files, root, a.cap) if a.collect_check else None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    wall = time.monotonic() - t0

    for r in results:
        if r["status"] == "EMPTY" and r["file"] in EXPECTED_EMPTY:
            r["status"] = "EMPTY (expected)"
    results.sort(key=lambda r: r["secs"])
    new, known, stale = classify(results, baseline, not a.no_baseline)
    w = max([len(r["file"]) for r in results] + [4])
    print(f"{'file':<{w}} {'coll':>5} {'pass':>5} {'fail':>5} {'skip':>5} {'err':>4} {'secs':>6}  status")
    for r in results:
        print(f"{r['file']:<{w}} {r['collected']:>5} {r['passed']:>5} {r['failed']:>5} "
              f"{r['skipped']:>5} {r['errors']:>4} {r['secs']:>6.1f}  {r['status']}"
              + (f" ({r['shards']} shards)" if r.get("shards") else ""))
        if r.get("detail"):
            print(f"    {r['detail']}")
    tot = {k: sum(r[k] for r in results) for k in ("collected", "passed", "failed", "skipped", "errors")}
    print(f"\nTOTAL collected={tot['collected']} passed={tot['passed']} failed={tot['failed']} "
          f"skipped={tot['skipped']} errors={tot['errors']}  wall={wall:.1f}s")
    n_coll = sum(1 for r in results if r["collected"] > 0)
    print(f"Discovered {len(files)} files; {n_coll} collected tests"
          + (f"; pytest --collect-only reports {coll} tests (runner counted {tot['collected']})"
             if a.collect_check else ""))

    bad_status = [r for r in results if r["status"] not in ("OK", "FAILED", "COLLECT ERROR", "EMPTY (expected)")]
    for r in bad_status:
        print(f"!! {r['status']}: {r['file']}")
    if a.collect_check and coll is None:
        print("!! collect check failed or timed out")
    elif a.collect_check and coll != tot["collected"]:
        print(f"!! collected mismatch: runner {tot['collected']} vs pytest {coll}")
        bad_status.append({"status": "MISMATCH"})
    for key, reason, old in new:
        print(f"NEW FAILURE {key}: {reason}" + (f"  (baseline had: {old})" if old else ""))
    if known:
        print(f"{len(known)} known failure(s) from baseline")
    for key in stale:
        print(f"STALE baseline entry now passes, remove it: {key}")

    if a.update_timings:
        if bad_status or wall >= a.deadline:
            print("REFUSED: run was not complete, timings unchanged.", file=sys.stderr)
        else:
            fresh_t = {r["file"]: round(r.get("total_secs", r["secs"]))
                       for r in sorted(results, key=lambda r: r["file"])}
            Path(a.timings).write_text(json.dumps(fresh_t, indent=2) + "\n", encoding="utf-8")
            print(f"Timings updated -> {a.timings}")

    if a.update_baseline:
        coll_err = [r["file"] for r in results if r["status"] == "COLLECT ERROR"]
        if bad_status or coll_err or wall >= a.deadline:
            why = ("collection error in " + ", ".join(coll_err)) if coll_err else "run was not complete"
            print(f"REFUSED: {why}, baseline unchanged.", file=sys.stderr)
            return 2
        fresh = {}
        extended = []
        for r in results:
            for k, v in r["failures"].items():
                old = baseline.get(k)
                if old is None or k in r.get("collect_keys", ()) or v in entry_reasons(old):
                    fresh[k] = old if (old is not None and k not in r.get("collect_keys", ())) else {"reason": v}
                else:
                    # known test, new signature: keep the old ones, add this one
                    fresh[k] = {**old, "reasons": entry_reasons(old) + [v]}
                    extended.append((k, v))
        added = sorted(set(fresh) - set(baseline))
        removed = sorted(set(baseline) - set(fresh))
        changed = sorted(k for k, _ in extended)
        baseline_path.write_text(json.dumps(dict(sorted(fresh.items())), indent=2) + "\n",
                                 encoding="utf-8")
        print(f"Baseline updated: +{len(added)} added, -{len(removed)} removed, "
              f"~{len(changed)} changed -> {baseline_path}")
        for tag, ks in (("+", added), ("-", removed)):
            for k in ks:
                print(f"  {tag} {k}")
        for k, v in extended:
            print(f"  ~ {k}: added new reason (kept the existing ones): {v}")
        return 0

    return 1 if (new or bad_status) else 0


if __name__ == "__main__":
    sys.exit(main())
