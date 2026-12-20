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

Baseline: tools/test_baseline_failures.json maps a test id (or a file with a
collection error) to {"reason": <normalized first line of the error>}. A failure
is "known" only when both id and reason match; a different reason is a NEW
failure. TIMEOUT, NOT RUN, crashes and empty collections can never be
baselined. The file ships as {}: the owner generates the real one with
--update-baseline after other fixes land.

Exit code 0 only when there are no new failures and nothing timed out or was
left unrun.
"""
from __future__ import annotations

import argparse
import json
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
           "failures": {}, "collect_error": False}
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
             deadline_at: float) -> dict:
    rel = path.relative_to(root).as_posix()
    out = {"file": rel, "collected": 0, "passed": 0, "failed": 0, "skipped": 0,
           "errors": 0, "secs": 0.0, "status": "", "failures": {}}
    remaining = deadline_at - time.monotonic()
    if remaining <= 0:
        out["status"] = "NOT RUN"
        return out
    xml_path = tmp / f"{idx}.xml"
    log_path = tmp / f"{idx}.log"
    cmd = [sys.executable, "-m", "pytest", str(path), "-q", "-p", "no:cacheprovider",
           f"--junitxml={xml_path}", f"--basetemp={tmp / f'bt{idx}'}",
           "-o", "junit_family=xunit2"]
    kw = {"start_new_session": True} if os.name != "nt" else {}
    start = time.monotonic()
    with open(log_path, "wb") as log:
        proc = subprocess.Popen(cmd, cwd=root, stdout=log, stderr=subprocess.STDOUT, **kw)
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
        out.update({k: parsed[k] for k in ("collected", "passed", "failed", "skipped", "errors", "failures")})
        if parsed["collected"] == 0 and not parsed["collect_error"]:
            out["status"] = "EMPTY"
        elif parsed["collect_error"]:
            out["status"] = "COLLECT ERROR"
        else:
            out["status"] = "OK" if rc == 0 else "FAILED"
    return out


def dotted(rel: str) -> str:
    return rel[:-3].replace("/", ".")


def classify(results: list[dict], baseline: dict, use_baseline: bool):
    new, known, stale = [], [], []
    seen_fail: set[str] = set()
    for r in results:
        for key, reason in r["failures"].items():
            seen_fail.add(key)
            entry = baseline.get(key) if use_baseline else None
            if entry is not None and entry.get("reason") == reason:
                known.append(key)
            else:
                new.append((key, reason, entry["reason"] if entry else None))
    ran = {r["file"] for r in results if r["status"] in ("OK", "FAILED", "COLLECT ERROR")}
    ran_mods = {dotted(f) for f in ran}
    for key in baseline:
        if key in seen_fail:
            continue
        file_part = key.split("::")[0]
        if file_part in ran or any(file_part == m or file_part.startswith(m + ".") for m in ran_mods):
            stale.append(key)
    return new, known, stale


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
    if a.update_baseline and (a.files or a.no_baseline):
        print("REFUSED: --update-baseline needs a complete, unfiltered run "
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
        with ThreadPoolExecutor(max_workers=max(1, a.workers)) as pool:
            futs = [pool.submit(run_file, f, root, tmp, i, a.cap, deadline_at)
                    for i, f in enumerate(files)]
            results = [f.result() for f in futs]
        coll = collect_check(files, root, a.cap) if a.collect_check else None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    wall = time.monotonic() - t0

    results.sort(key=lambda r: r["secs"])
    new, known, stale = classify(results, baseline, not a.no_baseline)
    w = max([len(r["file"]) for r in results] + [4])
    print(f"{'file':<{w}} {'coll':>5} {'pass':>5} {'fail':>5} {'skip':>5} {'err':>4} {'secs':>6}  status")
    for r in results:
        print(f"{r['file']:<{w}} {r['collected']:>5} {r['passed']:>5} {r['failed']:>5} "
              f"{r['skipped']:>5} {r['errors']:>4} {r['secs']:>6.1f}  {r['status']}")
        if r.get("detail"):
            print(f"    {r['detail']}")
    tot = {k: sum(r[k] for r in results) for k in ("collected", "passed", "failed", "skipped", "errors")}
    print(f"\nTOTAL collected={tot['collected']} passed={tot['passed']} failed={tot['failed']} "
          f"skipped={tot['skipped']} errors={tot['errors']}  wall={wall:.1f}s")
    n_coll = sum(1 for r in results if r["collected"] > 0)
    print(f"Discovered {len(files)} files; {n_coll} collected tests"
          + (f"; pytest --collect-only reports {coll} tests (runner counted {tot['collected']})"
             if a.collect_check else ""))

    bad_status = [r for r in results if r["status"] not in ("OK", "FAILED", "COLLECT ERROR")]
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

    if a.update_baseline:
        if bad_status or wall >= a.deadline:
            print("REFUSED: run was not complete, baseline unchanged.", file=sys.stderr)
            return 2
        fresh = {k: {"reason": v} for r in results for k, v in r["failures"].items()}
        added = sorted(set(fresh) - set(baseline))
        removed = sorted(set(baseline) - set(fresh))
        changed = sorted(k for k in set(fresh) & set(baseline) if fresh[k] != baseline[k])
        baseline_path.write_text(json.dumps(dict(sorted(fresh.items())), indent=2) + "\n",
                                 encoding="utf-8")
        print(f"Baseline updated: +{len(added)} added, -{len(removed)} removed, "
              f"~{len(changed)} changed -> {baseline_path}")
        for tag, ks in (("+", added), ("-", removed), ("~", changed)):
            for k in ks:
                print(f"  {tag} {k}")
        return 0

    return 1 if (new or bad_status) else 0


if __name__ == "__main__":
    sys.exit(main())
