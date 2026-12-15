#!/usr/bin/env python
"""Time the pre-push validation of one checkout's tools/deploy.py on a fixed workload.

    infra\\.venv\\Scripts\\python.exe tools/bench_prepush.py --code <checkout dir> --commit <sha> --base <sha>
    infra\\.venv\\Scripts\\python.exe tools/bench_prepush.py --code <checkout dir> --check   # import only

It runs what the pre-push hook runs (`deploy.py --pre-push` for refs/heads/gamma, with SHIP_ORCHESTRATED=1,
DEPLOY_NONINTERACTIVE=1 and DEPLOY_YES=1, as tools/ship.py sets them) from `--code`'s checkout, on `--commit`,
so two versions of deploy.py can be compared on the same work. To make the work the same every time, a small
runner imports that checkout's deploy.py and replaces the deciders that skip work:

  ingest tests      always run (test_files_changed reports the test files as changed)
  ui checks         always run, on the selection the files changed `--base..--commit` make
                    (ui_skip_decision says "run", popup_files_changed returns that file list)

Pre-push is validation only: `cdk diff` is the only AWS call, and the push is never made. The runner also keeps
the benchmark out of real state: the pass markers (validated, ui baseline, tests-ok) are not written, and the
timings record goes to local_data/bench-deploy-timings.jsonl instead of deploy-timings.jsonl, which ship.py's
step budgets read. The deploy lock is the real one, so a benchmark never overlaps a deploy. Like any
validation, it exports `--commit` under the main checkout's local_data/deploy-build, and cdk may copy a
refreshed cdk.context.json back.

It prints the wall time and the step table, saves the full output to local_data/bench-logs/ in the main
checkout and appends one JSON line to local_data/bench-prepush.jsonl there. `--check` only imports the
checkout's deploy.py and says which of the replaced functions it has: nothing runs.
"""
import argparse
import datetime
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ZERO_SHA = "0" * 40

# What the runner replaces in the checkout's deploy.py: name -> why. A name the checkout lacks is reported.
PATCHED = {
    "test_files_changed": "ingest tests always run",
    "popup_files_changed": "ui selection = files changed base..commit",
    "ui_skip_decision": "ui checks always run",
    "record_validated": "the validated marker is not written",
    "record_ui_baseline": "the ui baseline is not written",
    "_tests_ok_file": "the tests-ok marker goes to a scratch file",
    "report_timings": "the timings record goes to bench-deploy-timings.jsonl and to the harness",
}

RUNNER = r'''
import json, os, subprocess, sys, tempfile
from pathlib import Path

code, commit, base = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
check_only = os.environ.get("BENCH_CHECK") == "1"
sys.path.insert(0, str(code / "tools"))
import deploy

missing = [n for n in json.loads(os.environ["BENCH_PATCHED"]) if not hasattr(deploy, n)]
if check_only:
    print("bench check: imported " + str(Path(deploy.__file__).resolve()))
    print("bench check: missing from this deploy.py: " + (", ".join(missing) or "nothing"))
    print("bench check: pre-push lanes: " + ("yes" if hasattr(deploy, "run_lanes") else "no (sequential)"))
    sys.exit(0)
for n in missing:
    print(f"bench: note: this deploy.py has no {n}; nothing replaced", flush=True)

diff = subprocess.run(["git", "diff", "--name-only", "--no-renames", base, commit], cwd=code, capture_output=True,
                      text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
if diff.returncode:
    sys.exit("bench: git diff failed: " + diff.stderr.strip())
changed = [l for l in diff.stdout.splitlines() if l]
print(f"bench: ui selection from {len(changed)} files changed {base[:7]}..{commit[:7]}", flush=True)

scratch = Path(tempfile.mkdtemp(prefix="bench-prepush-"))
deploy.test_files_changed = lambda c: list(getattr(deploy, "TEST_FILES", ("run.py",)))
deploy.popup_files_changed = lambda c, files=(): list(changed)
deploy.ui_skip_decision = lambda stage, c, fingerprint, repo=None: (False, "bench: forced")
deploy.record_validated = lambda stage, c: print("bench: validated marker not written", flush=True)
deploy.record_ui_baseline = lambda *a, **k: None
deploy._tests_ok_file = lambda: scratch / "tests-ok"
deploy.TIMINGS_FILE = Path("local_data") / "bench-deploy-timings.jsonl"

real_report = deploy.report_timings
def report(timings, stage, c, source, path):
    real_report(timings, stage, c, source, path)
    try:
        Path(os.environ["BENCH_RECORD"]).write_text(json.dumps(timings.record(stage, c, source)), encoding="utf-8")
    except Exception as e:
        print(f"bench: could not save the record ({type(e).__name__})", flush=True)
deploy.report_timings = report

sys.argv = ["deploy.py", "--pre-push"]
sys.stdin = __import__("io").StringIO(f"refs/heads/gamma {commit} refs/heads/gamma {base}\n")
sys.exit(deploy.main())
'''


def git(cwd: Path, *args: str) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       stdin=subprocess.DEVNULL)
    return r.stdout.strip()


def main_checkout(code: Path) -> Path:
    common = Path(git(code, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    return common.parent if common.name == ".git" else code


def resolve(code: Path, rev: str) -> str:
    sha = git(code, "rev-parse", "--verify", "--quiet", rev + "^{commit}")
    if not sha:
        sys.exit(f"bench_prepush: no such commit in {code}: {rev}")
    return sha


def pump(stream, log, out=None) -> None:
    """Copy the child's lines to the log (utf-8) and the console. A character the console's code page cannot
    print (cdk's sparkles) is replaced, never raised: the benchmark must not die on its own output."""
    out = out or sys.stdout
    for line in stream:
        log.write(line)
        try:
            out.write(line)
        except UnicodeEncodeError:
            enc = getattr(out, "encoding", None) or "ascii"
            out.write(line.encode(enc, "replace").decode(enc))
        out.flush()


def kill_tree(proc) -> None:
    """End the child and everything it started."""
    if proc.poll() is None:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        else:
            proc.kill()


def step_table(record: dict) -> str:
    rows = record.get("steps", [])
    width = max([len(r["step"]) + (4 if r.get("within") else 0) for r in rows] + [5])
    lines = [f"{'step':<{width}}  {'status':<8}  {'seconds':>8}  note"]
    for r in rows:
        name = ("  - " + r["step"]) if r.get("within") else r["step"]
        lines.append(f"{name:<{width}}  {r['status']:<8}  {r['seconds']:>8.1f}  {r.get('note', '')}".rstrip())
    return "\n".join(lines)


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")   # a redirected stdout is cp1252 on Windows
    ap = argparse.ArgumentParser(description="Time one checkout's pre-push validation on a fixed workload.")
    ap.add_argument("--code", required=True, type=Path, help="the checkout whose tools/deploy.py is timed")
    ap.add_argument("--commit", help="the commit to validate (default: that checkout's HEAD)")
    ap.add_argument("--base", help="the commit whose diff to --commit picks the ui checks")
    ap.add_argument("--check", action="store_true", help="only import deploy.py and say what would be replaced")
    ap.add_argument("--label", default="", help="a name for this run in the JSON line")
    a = ap.parse_args(argv)
    code = a.code.resolve()
    if not (code / "tools" / "deploy.py").is_file():
        sys.exit(f"bench_prepush: {code} has no tools/deploy.py")
    main_dir = main_checkout(code)
    env = {**os.environ, "SHIP_ORCHESTRATED": "1", "DEPLOY_NONINTERACTIVE": "1", "DEPLOY_YES": "1",
           "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8", "BENCH_PATCHED": json.dumps(PATCHED)}
    for var in ("CLAUDECODE", "DEPLOY_SKIP_POPUPS", "DEPLOY_SKIP_PARTNERS", "DEPLOY_SKIP_OVERFLOW", "SKIP_DEPLOY"):
        env.pop(var, None)   # the workload is the same whoever launches it
    if not (env.get("AWS_PROFILE") or env.get("AWS_ACCESS_KEY_ID")):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import ship
        env["AWS_PROFILE"] = ship.DEPLOY_PROFILE   # as ship.py does, so cdk can resolve the account
    if a.check:
        env["BENCH_CHECK"] = "1"
        r = subprocess.run([sys.executable, "-c", RUNNER, str(code), "0" * 40, "0" * 40], cwd=code, env=env,
                           stdin=subprocess.DEVNULL)
        return r.returncode
    if not a.base:
        sys.exit("bench_prepush: --base is required (the commit the ui selection is measured from)")
    commit, base = resolve(code, a.commit or "HEAD"), resolve(code, a.base)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    logs = main_dir / "local_data" / "bench-logs"
    logs.mkdir(parents=True, exist_ok=True)
    log_path = logs / f"prepush-{commit[:7]}-{stamp}.log"
    with tempfile.TemporaryDirectory(prefix="bench-record-") as tmp:
        env["BENCH_RECORD"] = str(Path(tmp) / "record.json")
        print(f"bench_prepush: {code} (deploy.py as of {git(code, 'rev-parse', '--short', 'HEAD')}) on "
              f"{commit[:7]}, ui selection from {base[:7]}; log {log_path}", flush=True)
        began = time.monotonic()
        proc = subprocess.Popen([sys.executable, "-c", RUNNER, str(code), commit, base], cwd=code, env=env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace")
        try:
            with log_path.open("w", encoding="utf-8") as log:
                pump(proc.stdout, log)
            code_rc = proc.wait()
        finally:
            kill_tree(proc)   # a crash or Ctrl+C here must not orphan the validation
        wall = time.monotonic() - began
        rec_file = Path(tmp) / "record.json"
        record = json.loads(rec_file.read_text(encoding="utf-8")) if rec_file.exists() else {}
    print(f"\nbench_prepush: exit {code_rc}, wall {wall:.1f} s ({int(wall // 60)}m{wall % 60:04.1f}s)")
    if record:
        print(step_table(record))
    line = {"ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), "label": a.label,
            "code": str(code), "code_head": git(code, "rev-parse", "HEAD"), "commit": commit, "base": base,
            "exit": code_rc, "wall_s": round(wall, 1), "steps": record.get("steps", []), "log": str(log_path)}
    out = main_dir / "local_data" / "bench-prepush.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")
    print(f"bench_prepush: appended to {out}")
    return code_rc


if __name__ == "__main__":
    sys.exit(main())
