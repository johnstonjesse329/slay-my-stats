"""
tools/ui_checks.py -- which browser checks a change needs, which pages of them, and a runner that runs the
jobs side by side.

The browser checks (tools/check_*.py) each open pages of a local preview of the build. Running every one
after every change took about seven minutes, so the work is cut by page:

  PAGES                the profile tabs (overview, runs, solo-run, multi-run, partners, cards, relics, events,
                       seeds) and the site pages (home, players, op-runs, about, upload, whats-new, feedback).
  FILE_PAGES           a changed file -> the pages it can change (traced from the page entry points through the
                       renderer calls; a renderer used on several pages lists all of them).
  CHECKS               one row per check: its argv, the pages it visits, its weight and, for the checks that can
                       take them, --pages / --sizes filters (PAGE_FLAG / SIZE_FLAG) and a cost model.

A change runs a check when a page it changed is a page the check visits, and then only on those pages. Lists
for the files that are not in FILE_PAGES:

  SHARED               a change here can break any page: every check runs, on every page (stylesheets, the
                       build, scripts every page loads, the preview server).
  NO_UI                a file the browser checks cannot reach (hand-written page bodies, posts, a tool's own
                       page, scripts for pages no check opens). A decision, not a gap: it runs nothing.
  UNMAPPED_ON_PURPOSE  a file nobody has traced yet. It runs everything until someone maps it.

Any other file that looks like site UI (a stylesheet, a page, a js/ or site/ script) and is in none of the
lists is a gap: it runs everything and prints "unmapped: <file> (add it to tools/ui_checks.py)". A test
(infra/tests/test_deploy.py) fails while any tracked such file is in no list. A changed js/ or site/ script
also runs the bundle smoke check (tools/check_bundle_smoke.py: every page, no script error), a 20 second
safety net under the narrower checks. A change to the checks' own files (CHECK_FILES) runs every
check. A change to any other tools module a check script imports, directly or through other tools modules (derived
from the import lines, see importers_of()), runs the checks that import it, whole.

The unit of work is a job: a check plus the pages and window sizes it is told to do. A check that can take
--pages and --sizes is split into several jobs once its estimated time passes SPLIT_S (by window size, then
by pages), so the long checks stop being the long pole. A check that carries browser state from tab to tab
(check_popups hovers one open page through the tabs, check_polish and check_keyboard keep one page, check_charts
and check_layout_shift go through a fixed chain) stays whole. The jobs run concurrently as subprocesses under a
weighted slot cap (a job that runs two browsers at once weighs 2), each with a hard timeout whose whole process tree
is killed (counted as "could not run", printed loudly). All jobs finish, then their output prints in table
order. Exit codes of a check: 0 clean, 1 failed, anything else (2 is its own "could not run") could not run.

tools/deploy.py calls this for a gamma deploy. By hand, with infra\\.venv\\Scripts\\python.exe (it has
Playwright) after `python build_site.py`:

    python tools/ui_checks.py --changed origin/gamma     # what this checkout changed since that ref
                                                         # (commits and uncommitted work), same selection
    python tools/ui_checks.py --changed HEAD --dry-run   # only say which jobs it would run, and why
    python tools/ui_checks.py --all [--full-cls]         # everything (nightly sweep); --full-cls adds the
                                                         # full ~6 minute check_cls run
    python tools/ui_checks.py --list                     # the table
"""
import argparse
import ast
import fnmatch
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Slots running at once. A job weighs 1 unless it runs several browsers side by side, then one per browser.
# Full run measured on a 6-core, 12-thread machine: cap 9 = 98 s, cap 12 = 141 s, cap 16 = 149 s. More slots than
# this make the browsers starve each other, so the default does not grow with the cores.
# UI_CHECKS_CAP (or --cap) overrides it.
DEFAULT_CAP = 9


def default_cap() -> int:
    """Slots to run at once: UI_CHECKS_CAP if set, else DEFAULT_CAP."""
    env = os.environ.get("UI_CHECKS_CAP")
    return int(env) if env else DEFAULT_CAP
# A check estimated above this many seconds is split into jobs (by window size, then by page).
SPLIT_S = 40
# The two desktop windows the site is designed and used at; the by-hand run of check_popups covers more.
POPUP_SIZES = "1600x790,1920x1080"

PROFILE_PAGES = ("overview", "runs", "solo-run", "multi-run", "partners", "cards", "relics", "events", "seeds")
SITE_PAGES = ("home", "players", "op-runs", "hall-of-fame", "about", "upload", "whats-new", "feedback", "tips")
PAGES = PROFILE_PAGES + SITE_PAGES
RUN_PAGES = ("runs", "solo-run", "multi-run")


@dataclass(frozen=True)
class Check:
    name: str
    script: str                 # file in tools/
    args: tuple = ()
    pages: tuple = ()           # the pages it visits: a change to one of them selects it
    own_files: tuple = ()       # more files that run it whole (its script always does)
    weight: int = 1             # slots it takes
    group: str = "overflow"     # which DEPLOY_SKIP_* variable skips it: overflow, popups or partners
    usual_s: int = 120          # how long it takes whole and alone; its timeout is twice its estimate, at least 120 s
    # What can be cut. page_flag: the argument taking a comma list of page tokens (page_tokens maps a page to its
    # tokens where they differ); size_flag + sizes: the same for window sizes (a subset of the script's own default list).
    page_flag: str = ""
    page_tokens: tuple = ()     # ((page, (token, ...)), ...)
    size_flag: str = ""
    sizes: tuple = ()
    # Cost model of a job that takes pages and sizes, from timed runs: seconds = fixed_s + sizes * (size_s + pages * unit_s)
    fixed_s: float = 0
    size_s: float = 0
    unit_s: float = 0

    @property
    def own(self) -> str:
        return f"tools/{self.script}"

    @property
    def splittable(self) -> bool:
        return bool(self.size_flag)

    def tokens(self, page: str) -> tuple:
        return dict(self.page_tokens).get(page, (page,))

    def estimate(self, npages: int, nsizes: int) -> float:
        if not self.splittable:
            return self.usual_s
        return self.fixed_s + nsizes * (self.size_s + npages * self.unit_s)


# The 1600x790 desktop size is left out of overflow and cls_still: check_popups already covers it (POPUP_SIZES) and
# so does 1920x1080, and those checks never failed at this size alone. Run by hand, the scripts still default to it.
OVERFLOW_SIZES = ("1100x800", "1280x720", "1920x1080", "390x844m")
NUMBERS_SIZES = ("1920x1080", "390x844m")
CLS_STILL_SIZES = ("1920x1080", "1280x720", "390x844m")

# One row per browser check. `pages` is traced from what each script opens; when a check starts visiting
# another page, add it here.
CHECKS = (
    Check("overflow", "check_overflow.py",
          pages=("overview", "runs", "solo-run", "multi-run", "seeds", "relics", "players", "op-runs",
                 "hall-of-fame"),
          page_flag="--pages", page_tokens=(("solo-run", ("solo",)), ("multi-run", ("multi",))),
          size_flag="--sizes", sizes=OVERFLOW_SIZES, fixed_s=2, size_s=1, unit_s=3.5, usual_s=150),
    # Cards and Relics behave the same where they show the same kind of thing (switches, shared columns, sort).
    Check("sibling_pages", "check_sibling_pages.py", pages=("cards", "relics"), usual_s=20),
    # Tables in WebKit: on a phone, names, pictures, lines, sort arrows, column gaps and control edges; on wider
    # screens, Cards and Relics row names that are cut off.
    Check("phone_tables", "check_phone_tables.py", pages=("cards", "relics"), usual_s=120),
    Check("keyboard", "check_keyboard.py", pages=("runs", "solo-run"), usual_s=10),
    Check("polish", "check_polish.py", pages=("overview", "cards", "seeds", "runs", "events", "players", "op-runs"), usual_s=20),
    Check("layout_shift", "check_layout_shift.py", pages=("solo-run", "op-runs", "players", "home"), usual_s=25),
    Check("charts", "check_charts.py", pages=("overview", "solo-run", "multi-run"), usual_s=30),
    Check("daily_only", "check_daily_only.py", pages=("overview",), usual_s=5),
    Check("portraits", "check_portraits.py", pages=("overview",), usual_s=20),
    Check("nav_overlap", "check_nav_overlap.py", pages=("home", "about"), usual_s=15),
    Check("numbers", "check_numbers.py",
          pages=("overview", "runs", "solo-run", "partners", "cards", "relics", "events", "seeds", "players", "op-runs",
                 "hall-of-fame"),
          page_flag="--pages", size_flag="--sizes", sizes=NUMBERS_SIZES, fixed_s=1, size_s=3, unit_s=2.6, usual_s=60),
    Check("cls_still", "check_cls.py", args=("--still",), pages=("overview",),
          size_flag="--still-sizes", sizes=CLS_STILL_SIZES, fixed_s=2, size_s=38, usual_s=150),
    Check("popups", "check_popups.py", args=("--sizes", POPUP_SIZES), weight=2, group="popups",
          pages=("overview", "solo-run", "multi-run", "cards", "relics", "events", "seeds"), usual_s=75),
    Check("partners_sections", "check_partners_sections.py", pages=("partners",), group="partners",
          own_files=("tools/partners_pages.py",), usual_s=15),
    Check("table_clip", "check_table_clip.py", pages=("partners",), group="partners",
          own_files=("tools/partners_pages.py",), usual_s=10),
    # Repeat visits to a run link: kept month files are not downloaded again (boot.js fetchMonth).
    Check("run_link", "check_run_link.py", pages=("solo-run",), own_files=("tools/stall_server.mjs",),
          usual_s=22),
    Check("bundle_smoke", "check_bundle_smoke.py", pages=PAGES, usual_s=19),
)
# The checks' own files (check_domains.PAGE_CHECKS lists the same ones; tools/test_page_checks.py holds them equal). Not
# imported from there: check_domains names "*.py", which deploy.py would read as every script being loadable.
# stall_server.mjs is left out: check_month_stall.py uses it too.
CHECK_FILES = frozenset(f for c in CHECKS for f in (c.own, *c.own_files)) - {"tools/stall_server.mjs"}
# The full Overview-to-runs layout-shift run; only the nightly sweep (--all --full-cls) takes it.
CLS_FULL = Check("cls_full", "check_cls.py", usual_s=400)

# File -> the pages it can change. Traced from the page entry points (PAGE_RENDERERS in js/page-nav.js: updateAll for
# the Overview, renderDetailRunList / renderDetailRun, renderCardsPage, renderRelicsPage, renderEventsPage, renderSeeds,
# renderPartnersPage; renderOpBoard for /op-runs) through the functions each calls, treating the dispatchers
# (PAGE_RENDERERS, showPage, rerenderCurrentPage) as cuts. A renderer used on several pages names them all.
FILE_PAGES = {
    "js/partners.js": ("partners",),
    "js/relics-page.js": ("relics",),
    "js/cards-page.js": ("cards", "relics", "events"),
    "js/events-page.js": ("cards", "relics", "events"),
    "js/charts.js": ("overview", "partners") + RUN_PAGES,
    "js/fight-tables.js": ("overview",) + RUN_PAGES,
    "js/op-board.js": ("overview", "partners", "op-runs"),          # updateAll calls renderOpBoard; the Partners page reuses its tiles
    "js/run-help.js": RUN_PAGES,
    "js/whatif.js": RUN_PAGES,
    "js/run-records.js": ("overview", "partners", "op-runs") + RUN_PAGES,
    "js/seeds.js": ("overview", "partners", "op-runs", "seeds") + RUN_PAGES,
    "js/card-face.js": PROFILE_PAGES + ("op-runs",),
    "js/chart-expand.js": PROFILE_PAGES,                              # the Overview's and the run page's graphs open large
    "js/run-detail.js": PROFILE_PAGES + ("op-runs",),
    "site/home-intro.html": ("home",),
    "site/tips.js": ("tips",),
}
SHARED = (
    "dashboard.css", "site/*.css", "site/boot.js", "build_site.py", "run.py", "relic_rolls.py", "shop_prices_seed.py",
    "relic_prices.json", "card_shop.json", "vendor/*",
    "js/data.js", "js/game-builds.js", "js/page-nav.js", "js/sticky-offsets.js", "js/jump-bar.js", "js/jump-setup.js", "js/render-helpers.js", "js/update.js",
    "js/aggregation.js", "js/popup-place.js", "js/tooltip.js", "js/item-tips.js",
    "tools/serve_site.py", "tools/preview_server.py", "index.html",
)
# DEPLOY_SKIP_<this>=1 skips the checks of a group.
SKIP_VARS = {"overflow": "OVERFLOW", "popups": "POPUPS", "partners": "PARTNERS"}
# Files no browser check reaches. Scripts here still get the bundle smoke check (any js/ or site/ script does).
NO_UI = (
    "site/feedback.js", "site/speed.js", "site/whats-new.js", "site/upload.js",
    "site/pages/*.html", "site/whats-new/*.html",
    "tools/power_curve/*.html", "tools/render_spine_bosses.html",
)
# Untraced on purpose: they run everything until someone maps them. (Empty: everything is traced.)
UNMAPPED_ON_PURPOSE = ()
# What looks like site UI at all (the old OVERFLOW_FILES): a changed file matching one of these and nothing
# above is a gap.
UI_LOOKING = ("*.css", "*.html", "js/*.js", "site/*.js")
SMOKE_TRIGGERS = ("js/*.js", "site/*.js")


_TOOLS = Path(__file__).resolve().parent
_IMPORTERS: dict = {}     # the table's scripts -> {tools module path: names of the checks that import it}


def _tools_imports(script: Path) -> set:
    """The tools/X.py modules a script imports (import X / from X import ..., anywhere in the file)."""
    try:
        tree = ast.parse(script.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return set()
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names = [node.module]
        else:
            continue
        found |= {n.split(".")[0] for n in names if (_TOOLS / (n.split(".")[0] + ".py")).exists()}
    return found


def importers_of(table=CHECKS) -> dict:
    """tools module path ("tools/X.py") -> names of the checks whose script imports it, directly or through other
    tools modules. Cached."""
    key = tuple(c.script for c in table)
    if key not in _IMPORTERS:
        graph: dict = {}

        def deps(mod):
            if mod not in graph:
                graph[mod] = _tools_imports(_TOOLS / (mod + ".py"))
            return graph[mod]

        out: dict = {}
        for c in table:
            seen, todo = set(), [Path(c.script).stem]
            while todo:
                for d in deps(todo.pop()):
                    if d not in seen:
                        seen.add(d)
                        todo.append(d)
            for m in seen:
                out.setdefault(f"tools/{m}.py", []).append(c.name)
        _IMPORTERS[key] = out
    return _IMPORTERS[key]


def matches(path: str, patterns) -> bool:
    return any(fnmatch.fnmatch(path, p) for p in patterns)


def pages_of(path: str):
    """The pages a FILE_PAGES file can change, or None when it is not listed."""
    for pattern, pages in FILE_PAGES.items():
        if fnmatch.fnmatch(path, pattern):
            return pages
    return None


@dataclass
class Selection:
    picked: dict                                  # check name -> [files that picked it] (empty: changes unknown)
    unmapped: list                                # changed UI-looking files in no list: (file, deliberate)
    ignored: list                                 # changed files that need no browser check
    pages: dict = field(default_factory=dict)     # check name -> pages to do, or None for the whole check

    def checks(self, table=CHECKS):
        return [c for c in table if c.name in self.picked]


def select(changed, table=CHECKS) -> Selection:
    """The checks, and on which pages, a set of changed files needs. `changed` None (the diff can't be told) selects all."""
    if changed is None:
        return Selection({c.name: [] for c in table}, [], [], {c.name: None for c in table})
    whole: dict = {}        # check name -> files that run it whole
    page_hits: dict = {}    # page -> files that change it
    unmapped, ignored = [], []
    smoke = [c.name for c in table if c.name == "bundle_smoke"]

    def run_whole(names, path):
        for n in names:
            files = whole.setdefault(n, [])
            if path not in files:
                files.append(path)

    for path in changed:
        path = path.replace("\\", "/")
        if matches(path, SMOKE_TRIGGERS):
            run_whole(smoke, path)        # any script gets the smoke check, mapped or not
        if matches(path, SHARED) or path in CHECK_FILES:   # a changed check: run every one
            run_whole([c.name for c in table], path)
            continue
        if matches(path, UNMAPPED_ON_PURPOSE):
            unmapped.append((path, True))
            run_whole([c.name for c in table], path)
            continue
        own = [c.name for c in table if path == c.own or path in c.own_files] + importers_of(table).get(path, [])
        run_whole(own, path)
        pages = pages_of(path)
        if pages is not None:
            for p in pages:
                page_hits.setdefault(p, []).append(path)
            continue
        if own or matches(path, NO_UI):
            if not own:
                ignored.append(path)
            continue
        if matches(path, UI_LOOKING):
            unmapped.append((path, False))
            run_whole([c.name for c in table], path)
        else:
            ignored.append(path)

    picked, todo = {}, {}
    for c in table:
        if c.name in whole:
            picked[c.name] = list(whole[c.name])
            todo[c.name] = None
        else:
            hit = [p for p in c.pages if p in page_hits]
            if hit:
                files = []
                for p in hit:
                    files += [f for f in page_hits[p] if f not in files]
                picked[c.name] = files
                todo[c.name] = tuple(hit)
    return Selection(picked, unmapped, ignored, todo)


_BUILD_SIDE: list = []


def build_side() -> set:
    """The tools modules the build and the preview server import (art_manifest and the like). Cached."""
    if not _BUILD_SIDE:
        seen: set = set()
        todo = [_TOOLS.parent / p for p in SHARED if p.endswith(".py")]
        while todo:
            for mod in _tools_imports(todo.pop()) - seen:
                seen.add(mod)
                todo.append(_TOOLS / (mod + ".py"))
        _BUILD_SIDE.append({f"tools/{m}.py" for m in seen})
    return _BUILD_SIDE[0]


def job_pages(job) -> set:
    """The pages a job does: those its page argument names, else all its check visits."""
    c = job.check
    if not c.page_flag or c.page_flag not in job.extra:
        return set(c.pages)
    told = set(job.extra[job.extra.index(c.page_flag) + 1].split(","))
    return {p for p in c.pages if told >= set(c.tokens(p))}


def affects(job, path: str) -> bool:
    """Whether a change to `path` can change what `job` finds. Only a file select() places (on other checks or
    other pages) or NO_UI names can be left out; a file it merely ignores, or does not know, counts."""
    if matches(path, NO_UI):
        return path.startswith("site/")   # the build reads site/: its scripts load on every page
    if path in build_side() or job.check not in CHECKS:
        return True
    sel = select([path])
    if path in sel.ignored:
        return True
    if job.check.name not in sel.picked:
        return False
    pages = sel.pages[job.check.name]
    return pages is None or bool(job_pages(job) & set(pages))


# ---------------------------------------------------------------------------
# Jobs: a check, the pages and window sizes it is told to do
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Job:
    check: Check
    extra: tuple = ()       # --pages / --sizes arguments added to the check's own
    label: str = ""
    est: float = 0

    @property
    def weight(self) -> int:
        return self.check.weight

    @property
    def timeout(self) -> int:
        return int(max(120, 2 * self.est))

    @property
    def argv(self) -> tuple:
        return self.check.args + self.extra

    @staticmethod
    def whole(check: Check) -> "Job":
        return Job(check, (), check.name, check.usual_s)


def plan_jobs(sel: Selection, table=CHECKS, skipped_groups=()) -> list:
    """The jobs for a selection: one per check, split by window size and then by page when its estimate passes SPLIT_S."""
    jobs = []
    for c in sel.checks(table):
        if c.group in skipped_groups:
            continue
        pages = sel.pages.get(c.name)
        pages = list(c.pages) if pages is None else list(pages)
        if not c.splittable:
            jobs.append(Job.whole(c))
            continue
        def job(pg, sizes, c=c):
            extra, label = [], c.name
            if c.page_flag and set(pg) != set(c.pages):
                extra += [c.page_flag, ",".join(t for p in pg for t in c.tokens(p))]
                label += f"[{','.join(pg)}]"
            if set(sizes) != set(c.sizes):
                extra += [c.size_flag, ",".join(sizes)]
                label += f"@{','.join(sizes)}"
            return Job(c, tuple(extra), label, c.estimate(len(pg), len(sizes)))
        def split(pg, sizes, c=c):
            one = job(pg, sizes)
            if one.est <= SPLIT_S:
                return [one]
            if len(sizes) > 1:
                return [j for s in sizes for j in split(pg, (s,))]
            if c.page_flag and len(pg) > 1:
                mid = len(pg) // 2
                return split(pg[:mid], sizes) + split(pg[mid:], sizes)
            return [one]
        jobs += split(tuple(pages), tuple(c.sizes))
    return jobs


def describe(sel: Selection, table=CHECKS, skipped_groups=()) -> str:
    """The selection as printed lines: unmapped files, what runs (on which pages) and why, what was skipped."""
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
            pages = sel.pages.get(c.name)
            where = "" if pages is None or len(pages) == len(c.pages) else f" on {','.join(pages)}"
            ran.append(f"{c.name}{where} [{why}]")
        else:
            skipped.append(f"{c.name} (no covered page changed)")
    lines.append("selected: " + ("; ".join(ran) if ran else "none"))
    if skipped:
        lines.append("skipped: " + "; ".join(skipped))
    return "\n".join(lines)


def describe_jobs(jobs) -> str:
    return f"jobs: {len(jobs)}, about {sum(j.est for j in jobs):.0f} s of work: " + ", ".join(f"{j.label} (~{j.est:.0f} s)" for j in jobs)


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------

@dataclass
class Result:
    job: Job
    code: int | None            # None: killed at its timeout
    out: str
    err: str
    seconds: float
    timed_out: bool = False

    @property
    def check(self) -> Check:
        return self.job.check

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


CANCEL = threading.Event()   # set by tools/deploy.py when it is interrupted: no new job starts
_LIVE: set = set()           # the job processes running now
_LIVE_LOCK = threading.Lock()


def kill_all() -> None:
    """End every job running now, with its whole process tree."""
    with _LIVE_LOCK:
        procs = list(_LIVE)
    for proc in procs:
        kill_tree(proc)


def run_one(job: Job, env, cwd, python, timeout=None) -> Result:
    """Run one job as a subprocess in its own temp folder (TEMP, TMP and TMPDIR point at it, removed after), so
    nothing a job or its browser and preview server write to temp is shared with a job running beside it."""
    started = time.time()
    if CANCEL.is_set():
        return Result(job, -1, "", "cancelled", 0.0)
    scratch = tempfile.mkdtemp(prefix="smst-ui-job-")
    env = {**(os.environ if env is None else env), "TEMP": scratch, "TMP": scratch, "TMPDIR": scratch}
    argv = [python, str(Path(cwd) / "tools" / job.check.script), *job.argv]
    kw = {} if sys.platform == "win32" else {"start_new_session": True}
    proc = None
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", **kw)
        limit = job.timeout if timeout is None else timeout
        with _LIVE_LOCK:
            _LIVE.add(proc)
        if CANCEL.is_set():   # the interrupt came while it started
            kill_tree(proc)
        try:
            out, err = proc.communicate(timeout=limit)
            return Result(job, proc.returncode, out, err, time.time() - started)
        except subprocess.TimeoutExpired:
            kill_tree(proc)
            try:
                out, err = proc.communicate(timeout=15)
            except Exception:
                out, err = "", ""
            return Result(job, None, out or "", err or "", time.time() - started, timed_out=True)
    finally:
        with _LIVE_LOCK:
            _LIVE.discard(proc)
        shutil.rmtree(scratch, ignore_errors=True)


def schedule_order(jobs) -> list:
    """The order jobs are started in: longest estimate first (a long job started late finishes last, alone), the
    heavier job first among equals, then the order given. Only the start order: which jobs run and what
    each reports does not depend on it."""
    return sorted(jobs, key=lambda j: (-j.est, -j.weight))


def run_checks(jobs, env=None, cwd=ROOT, cap=None, python=None, timeouts=None) -> list:
    """Run jobs (or whole Checks) side by side under the slot cap; every one finishes. Returns the Results in the order given.
    `timeouts` maps a job label to its timeout in seconds."""
    cap = cap or default_cap()
    python = python or sys.executable
    timeouts = timeouts or {}
    jobs = [j if isinstance(j, Job) else Job.whole(j) for j in jobs]
    pending = schedule_order(jobs)
    results: dict = {}
    cv = threading.Condition()
    used = 0
    live = 0

    def worker(j):
        nonlocal used, live
        try:
            r = run_one(j, env, cwd, python, timeouts.get(j.label))
        except Exception as exc:   # the runner itself failed: not a verdict on the page
            r = Result(j, -1, "", f"{type(exc).__name__}: {exc}", 0.0)
        with cv:
            results[j.label] = r
            used -= j.weight
            live -= 1
            cv.notify_all()

    with cv:
        while pending or live:
            nxt = next((j for j in pending if used == 0 or used + j.weight <= cap), None)
            if nxt is None:
                cv.wait()
                continue
            pending.remove(nxt)
            used += nxt.weight
            live += 1
            threading.Thread(target=worker, args=(nxt,), daemon=True).start()
    return [results[j.label] for j in jobs]


def report(results, out=None) -> tuple:
    """Print each job's block in the order given. Returns (check names that failed, check names that could not run)."""
    out = out or sys.stdout
    failed, unrun = [], []
    for r in results:
        name = r.job.label or r.check.name
        head = f"-- {name}: {r.status} ({r.seconds:.0f} s)"
        if r.timed_out:
            head = (f"-- {name}: COULD NOT RUN, killed at its {r.job.timeout} s timeout ({r.seconds:.0f} s) "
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


def order_for_report(jobs, table=CHECKS):
    """Jobs in table order (and in plan order within a check)."""
    index = {c.name: i for i, c in enumerate(table)}
    return sorted(jobs, key=lambda j: index.get(j.check.name, len(index)))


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
    if new.returncode:
        return None
    return sorted({l for l in (tracked.stdout + new.stdout).splitlines() if l})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run the browser checks a change needs (local only).")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--changed", metavar="BASE_REF", help="select by what this checkout changed since BASE_REF")
    g.add_argument("--all", action="store_true", help="run every check (the nightly sweep)")
    g.add_argument("--list", action="store_true", help="print the table")
    ap.add_argument("--full-cls", action="store_true", help="with --all: also the full check_cls run (~6 min)")
    ap.add_argument("--cap", type=int, help=f"slots running at once (default {DEFAULT_CAP}; UI_CHECKS_CAP also sets it)")
    ap.add_argument("--dry-run", action="store_true", help="print the selection and run nothing")
    args = ap.parse_args(argv)
    if args.list:
        for c in CHECKS:
            cut = (f"  --pages {c.page_flag}" if c.page_flag else "") + (f"  sizes {c.size_flag}" if c.size_flag else "")
            print(f"{c.name:18} weight {c.weight}  ~{c.usual_s:3d} s  {c.own} {' '.join(c.args)}{cut}\n{'':18} pages: {', '.join(c.pages)}")
        print("\nFILE_PAGES:")
        for f, p in FILE_PAGES.items():
            print(f"  {f}: {', '.join(p)}")
        print("SHARED (every check, every page): " + ", ".join(SHARED))
        print("NO_UI (none): " + ", ".join(NO_UI))
        print("UNMAPPED_ON_PURPOSE (every check): " + (", ".join(UNMAPPED_ON_PURPOSE) or "(none)"))
        return 0
    if args.all:
        sel = select(None)
        table = CHECKS + ((CLS_FULL,) if args.full_cls else ())
        if args.full_cls:
            sel.picked[CLS_FULL.name] = []
            sel.pages[CLS_FULL.name] = None
    else:
        changed = changed_since(args.changed)
        if changed is None:
            print(f"ui_checks: git could not diff against {args.changed}; running everything")
        sel = select(changed)
        table = CHECKS
    jobs = order_for_report(plan_jobs(sel, table), table)
    print(describe(sel, table), flush=True)
    if jobs:
        print(describe_jobs(jobs), flush=True)
    if args.dry_run or not jobs:
        return 0
    started = time.time()
    results = run_checks(jobs, env=dict(os.environ), cap=args.cap)
    failed, unrun = report(results)
    print(f"ui_checks: {len(results)} jobs in {time.time() - started:.0f} s; "
          f"failed: {', '.join(failed) or 'none'}; could not run: {', '.join(unrun) or 'none'}")
    return 1 if failed else (2 if unrun else 0)


if __name__ == "__main__":
    import cpu_affinity
    cpu_affinity.avoid_cpu0()   # every process this run starts inherits it
    sys.exit(main())
