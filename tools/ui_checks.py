"""
tools/ui_checks.py -- which browser checks a change needs, and a runner that runs them side by side.

The browser checks (tools/check_*.py) each open pages of a local preview of the build. Running every one
after every change took about seven minutes, so each check lists the files whose change can break what it
looks at, and a change runs only the checks it can reach (CHECKS below: one row per check, its argv, its
covered globs, its weight). Three more lists decide the files that are not in a check's row:

  SHARED               a change here can break any page: every check runs (stylesheets, the build, the
                       scripts every page loads, the preview server, the checks' shared modules).
  NO_UI                a file the browser checks cannot reach (hand-written page bodies, posts, a tool's own
                       page, scripts for pages no check opens). A decision, not a gap: it runs nothing.
  UNMAPPED_ON_PURPOSE  a file nobody has traced yet. It runs everything until someone maps it.

Any other file that looks like site UI (a stylesheet, a page, a js/ or site/ script) and is in none of the
lists is a gap: it runs everything and prints "unmapped: <file> (add it to tools/ui_checks.py)". A test
(infra/tests/test_deploy.py) fails while any tracked such file is in no list. A changed js/ or site/ script
also runs the bundle smoke check (tools/check_bundle_smoke.py: every page, no script error), a 15 second
safety net under the narrower checks.

The selected checks run concurrently as subprocesses under a weighted slot cap (a check that opens three
browsers weighs 3), each with a hard timeout whose whole process tree is killed (counted as "could not
run", printed loudly). All selected checks finish, then their output prints in table order. Exit codes of a
check: 0 clean, 1 failed, anything else (2 is its own "could not run") could not run.

tools/deploy.py calls this for a gamma deploy. By hand, with infra\\.venv\\Scripts\\python.exe (it has
Playwright) after `python build_site.py`:

    python tools/ui_checks.py --changed origin/gamma     # what this checkout changed since that ref
                                                         # (commits and uncommitted work), same selection
    python tools/ui_checks.py --changed HEAD --dry-run   # only say which checks it would run, and why
    python tools/ui_checks.py --all [--full-cls]         # everything (nightly sweep); --full-cls adds the
                                                         # full ~6 minute check_cls run
    python tools/ui_checks.py --list                     # the table
"""
import argparse
import fnmatch
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Slots running at once. A check weighs 1 unless it runs several browsers itself. See the benchmark in the
# commit that set it (all 12 checks: cap 3 = 229 s, cap 4 = 221 s, cap 6 = 153 s, the longest check alone);\n# UI_CHECKS_CAP (or --cap) overrides it.
DEFAULT_CAP = 6
# The two desktop windows the site is designed and used at; the by-hand run of check_popups covers more.
POPUP_SIZES = "1600x790,1920x1080"


@dataclass(frozen=True)
class Check:
    name: str
    script: str                 # file in tools/
    args: tuple = ()
    globs: tuple = ()           # files whose change runs this check (its own script always does)
    weight: int = 1             # slots it takes
    group: str = "overflow"     # which DEPLOY_SKIP_* variable skips it: overflow, popups or partners
    usual_s: int = 120          # how long it usually takes alone; its timeout is twice that, at least 120 s

    @property
    def timeout(self) -> int:
        return max(120, 2 * self.usual_s)

    @property
    def own(self) -> str:
        return f"tools/{self.script}"


# One row per browser check. Traced from what each script opens and the selectors it reads; when a check
# starts looking at something new, add the file that draws it here.
CHECKS = (
    Check("overflow", "check_overflow.py",
          globs=("js/run-detail.js", "js/card-face.js", "js/seeds.js", "js/relics-page.js", "js/cards-page.js",
                 "js/render-helpers.js", "js/op-board.js", "js/partners.js", "site/home-intro.html"),
          usual_s=150),
    Check("keyboard", "check_keyboard.py",
          globs=("js/run-detail.js", "js/page-nav.js", "js/tooltip.js")),
    Check("polish", "check_polish.py",
          globs=("js/page-nav.js", "js/render-helpers.js", "js/cards-page.js", "js/run-detail.js", "js/op-board.js")),
    Check("layout_shift", "check_layout_shift.py",
          globs=("js/card-face.js", "js/run-detail.js", "js/item-tips.js", "js/op-board.js", "site/home-intro.html")),
    Check("charts", "check_charts.py",
          globs=("js/charts.js", "js/run-detail.js", "js/update.js", "js/aggregation.js", "js/render-helpers.js")),
    Check("daily_only", "check_daily_only.py",
          globs=("js/page-nav.js", "js/update.js", "js/render-helpers.js", "js/cards-page.js")),
    Check("numbers", "check_numbers.py",
          globs=("js/update.js", "js/render-helpers.js", "js/run-detail.js", "js/partners.js", "js/cards-page.js",
                 "js/relics-page.js", "js/events-page.js", "js/seeds.js", "js/fight-tables.js", "js/op-board.js",
                 "js/charts.js", "js/card-face.js")),
    Check("cls_still", "check_cls.py", args=("--still",),
          globs=("js/render-helpers.js", "js/update.js", "js/charts.js", "js/page-nav.js", "js/sticky-offsets.js"),
          usual_s=150),
    Check("popups", "check_popups.py", args=("--sizes", POPUP_SIZES), weight=3, group="popups",
          globs=("js/popup-place.js", "js/tooltip.js", "js/item-tips.js", "js/run-detail.js", "js/card-face.js",
                 "js/events-page.js", "js/render-helpers.js", "js/seeds.js", "js/cards-page.js", "js/relics-page.js",
                 "js/page-nav.js", "js/sticky-offsets.js"),
          usual_s=60),
    Check("partners_sections", "check_partners_sections.py", group="partners", usual_s=30,
          globs=("js/partners.js", "js/card-face.js", "js/page-nav.js", "tools/partners_pages.py")),
    Check("table_clip", "check_table_clip.py", group="partners", usual_s=30,
          globs=("js/partners.js", "tools/partners_pages.py")),
    Check("bundle_smoke", "check_bundle_smoke.py", usual_s=20, globs=()),
)
# The full Overview-to-runs layout-shift run; only the nightly sweep (--all --full-cls) takes it.
CLS_FULL = Check("cls_full", "check_cls.py", usual_s=400)

SHARED = (
    "dashboard.css", "site/*.css", "site/boot.js", "build_site.py", "run.py", "vendor/*",
    "js/data.js", "js/page-nav.js", "js/sticky-offsets.js", "js/render-helpers.js", "js/update.js",
    "js/aggregation.js", "js/popup-place.js", "js/tooltip.js", "js/item-tips.js",
    "tools/serve_site.py", "tools/check_popups.py", "tools/check_overflow.py", "index.html",
)
# DEPLOY_SKIP_<this>=1 skips the checks of a group.
SKIP_VARS = {"overflow": "OVERFLOW", "popups": "POPUPS", "partners": "PARTNERS"}
# Files no browser check reaches. Scripts here still get the bundle smoke check (any js/ or site/ script does).
NO_UI = (
    "site/feedback.js", "site/whats-new.js", "site/upload.js",
    "site/pages/*.html", "site/whats-new/*.html",
    "tools/power_curve/*.html", "tools/render_spine_bosses.html",
)
# Untraced on purpose: they run everything until someone maps them.
UNMAPPED_ON_PURPOSE = ("js/run-help.js", "js/run-records.js", "js/whatif.js")
# What looks like site UI at all (the old OVERFLOW_FILES): a changed file matching one of these and nothing
# above is a gap.
UI_LOOKING = ("*.css", "*.html", "js/*.js", "site/*.js")
SMOKE_TRIGGERS = ("js/*.js", "site/*.js")


def matches(path: str, patterns) -> bool:
    return any(fnmatch.fnmatch(path, p) for p in patterns)


@dataclass
class Selection:
    picked: dict            # check name -> [files that picked it] (empty list: the changes are unknown)
    unmapped: list          # changed UI-looking files in no list: (file, deliberate)
    ignored: list           # changed files that need no browser check

    def checks(self, table=CHECKS):
        return [c for c in table if c.name in self.picked]


def select(changed, table=CHECKS) -> Selection:
    """The checks a set of changed files needs. `changed` None (the diff can't be told) selects them all."""
    if changed is None:
        return Selection({c.name: [] for c in table}, [], [])
    picked: dict = {}
    unmapped, ignored = [], []

    def pick(name, path):
        files = picked.setdefault(name, [])
        if path not in files:
            files.append(path)

    for path in changed:
        path = path.replace("\\", "/")
        if matches(path, SHARED):
            for c in table:
                pick(c.name, path)
            continue
        if matches(path, UNMAPPED_ON_PURPOSE):
            unmapped.append((path, True))
            for c in table:
                pick(c.name, path)
            continue
        hit = False
        for c in table:
            if path == c.own or matches(path, c.globs):
                pick(c.name, path)
                hit = True
        if matches(path, SMOKE_TRIGGERS) and any(c.name == "bundle_smoke" for c in table):
            pick("bundle_smoke", path)    # any script gets the smoke check, mapped or not
        if hit:
            continue
        if matches(path, NO_UI):
            ignored.append(path)
            continue
        if matches(path, UI_LOOKING):
            unmapped.append((path, False))
            for c in table:
                pick(c.name, path)
        else:
            ignored.append(path)
    return Selection(picked, unmapped, ignored)


def describe(sel: Selection, table=CHECKS, skipped_groups=()) -> str:
    """The selection as printed lines: unmapped files, what runs and why, what was skipped."""
    lines = []
    for path, deliberate in sel.unmapped:
        lines.append(f"unmapped: {path} (add it to tools/ui_checks.py)" if not deliberate
                     else f"unmapped: {path} (untraced on purpose, so every check runs)")
    ran, skipped = [], []
    for c in table:
        if c.name in sel.picked:
            if c.group in skipped_groups:
                skipped.append(f"{c.name} (DEPLOY_SKIP_{SKIP_VARS[c.group]}=1)")
                continue
            files = sel.picked[c.name]
            why = "changed files unknown" if not files else ", ".join(files[:3]) + (f" +{len(files) - 3} more" if len(files) > 3 else "")
            ran.append(f"{c.name} [{why}]")
        else:
            skipped.append(f"{c.name} (no covered file changed)")
    lines.append("selected: " + ("; ".join(ran) if ran else "none"))
    if skipped:
        lines.append("skipped: " + "; ".join(skipped))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------

@dataclass
class Result:
    check: Check
    code: int | None            # None: killed at its timeout
    out: str
    err: str
    seconds: float
    timed_out: bool = False

    @property
    def status(self) -> str:
        if self.timed_out:
            return "could not run"
        return {0: "ok", 1: "FAILED"}.get(self.code, "could not run")


def kill_tree(proc) -> None:
    """End a process and everything it started (a check starts a server and browsers of its own)."""
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    else:
        import signal
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()


def run_one(check: Check, env, cwd, python, timeout=None) -> Result:
    started = time.time()
    argv = [python, str(Path(cwd) / "tools" / check.script), *check.args]
    kw = {} if sys.platform == "win32" else {"start_new_session": True}
    proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", **kw)
    limit = check.timeout if timeout is None else timeout
    try:
        out, err = proc.communicate(timeout=limit)
        return Result(check, proc.returncode, out, err, time.time() - started)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        try:
            out, err = proc.communicate(timeout=15)
        except Exception:
            out, err = "", ""
        return Result(check, None, out or "", err or "", time.time() - started, timed_out=True)


def run_checks(checks, env=None, cwd=ROOT, cap=None, python=None, timeouts=None) -> list:
    """Run `checks` side by side under the slot cap; every one finishes. Returns the Results in the order given."""
    cap = cap or int(os.environ.get("UI_CHECKS_CAP") or DEFAULT_CAP)
    python = python or sys.executable
    timeouts = timeouts or {}
    pending = sorted(checks, key=lambda c: -c.usual_s)   # the long ones first, so they don't finish last alone
    results: dict = {}
    cv = threading.Condition()
    used = 0
    live = 0

    def worker(c):
        nonlocal used, live
        try:
            r = run_one(c, env, cwd, python, timeouts.get(c.name))
        except Exception as exc:   # the runner itself failed: not a verdict on the page
            r = Result(c, -1, "", f"{type(exc).__name__}: {exc}", 0.0)
        with cv:
            results[c.name] = r
            used -= c.weight
            live -= 1
            cv.notify_all()

    with cv:
        while pending or live:
            nxt = next((c for c in pending if used == 0 or used + c.weight <= cap), None)
            if nxt is None:
                cv.wait()
                continue
            pending.remove(nxt)
            used += nxt.weight
            live += 1
            threading.Thread(target=worker, args=(nxt,), daemon=True).start()
    return [results[c.name] for c in checks]


def report(results, out=None) -> tuple:
    """Print each check's block in the order given. Returns (names that failed, names that could not run)."""
    out = out or sys.stdout
    failed, unrun = [], []
    for r in results:
        name = r.check.name
        head = f"-- {name}: {r.status} ({r.seconds:.0f} s)"
        if r.timed_out:
            head = (f"-- {name}: COULD NOT RUN, killed at its {r.check.timeout} s timeout ({r.seconds:.0f} s) "
                    "-- no verdict, run it by hand")
        print(head, file=out, flush=True)
        prefix = r.check.script.removesuffix(".py")
        lines = [l for l in r.out.splitlines() if l.startswith(("FAIL", prefix + ":", "check_"))]
        shown = lines[-40:] or ([f"{prefix}: exit {r.code}"] if r.status != "ok" and not r.timed_out else [])
        for l in shown:
            print("   " + l, file=out, flush=True)
        if r.status == "FAILED":
            failed.append(name)
        elif r.status == "could not run":
            unrun.append(name)
            if not r.timed_out:
                reason = (r.err.strip().splitlines() or ["no reason given"])[-1][:300]
                print(f"   Note: {name} could not run: {reason}", file=out, flush=True)
    return failed, unrun


# ---------------------------------------------------------------------------
# What changed (by hand)
# ---------------------------------------------------------------------------

def changed_since(ref: str, cwd=ROOT) -> list | None:
    """Files that differ between `ref` and the working tree (commits, uncommitted and new files); None if git can't tell.
    A rename lists both paths (--no-renames)."""
    def git(*a):
        return subprocess.run(["git", *a], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
    tracked = git("diff", "--name-only", "--no-renames", ref, "--")
    if tracked.returncode:
        return None
    new = git("ls-files", "--others", "--exclude-standard")
    return sorted({l for l in (tracked.stdout + (new.stdout if not new.returncode else "")).splitlines() if l})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run the browser checks a change needs (local only).")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--changed", metavar="BASE_REF", help="select by what this checkout changed since BASE_REF")
    g.add_argument("--all", action="store_true", help="run every check (the nightly sweep)")
    g.add_argument("--list", action="store_true", help="print the table")
    ap.add_argument("--full-cls", action="store_true", help="with --all: also the full check_cls run (~6 min)")
    ap.add_argument("--cap", type=int, help=f"slots running at once (default {DEFAULT_CAP})")
    ap.add_argument("--dry-run", action="store_true", help="print the selection and run nothing")
    args = ap.parse_args(argv)
    if args.list:
        for c in CHECKS:
            print(f"{c.name:18} weight {c.weight}  ~{c.usual_s:3d} s  {c.own} {' '.join(c.args)}\n{'':18} {', '.join(c.globs) or '(any js/ or site/ script)'}")
        print("\nSHARED (every check): " + ", ".join(SHARED))
        print("NO_UI (none): " + ", ".join(NO_UI))
        print("UNMAPPED_ON_PURPOSE (every check): " + ", ".join(UNMAPPED_ON_PURPOSE))
        return 0
    if args.all:
        sel = select(None)
        table = CHECKS + ((CLS_FULL,) if args.full_cls else ())
        sel.picked.update({CLS_FULL.name: []} if args.full_cls else {})
    else:
        changed = changed_since(args.changed)
        if changed is None:
            print(f"ui_checks: git could not diff against {args.changed}; running everything")
        sel = select(changed)
        table = CHECKS
    print(describe(sel, table), flush=True)
    todo = sel.checks(table)
    if args.dry_run or not todo:
        return 0
    started = time.time()
    results = run_checks(todo, env=dict(os.environ), cap=args.cap)
    failed, unrun = report(results)
    print(f"ui_checks: {len(results)} checks in {time.time() - started:.0f} s; "
          f"failed: {', '.join(failed) or 'none'}; could not run: {', '.join(unrun) or 'none'}")
    return 1 if failed else (2 if unrun else 0)


if __name__ == "__main__":
    sys.exit(main())
