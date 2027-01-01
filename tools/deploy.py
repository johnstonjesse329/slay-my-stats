"""
deploy.py — Push the committed site + infra to AWS.

The push only VALIDATES; tools/ship.py deploys what git accepted. githooks/pre-push runs
`deploy.py --pre-push` whenever main or gamma is pushed (set up once per clone, and again after main
changes, with `python tools/install_shared_hooks.py`). It does everything that writes nothing live (export, page check,
ingest tests, feedback-table and gamma gates, `cdk diff`, art check, site build, browser checks; prod skips the
site lane, since gamma passed the same commit and the live phase rebuilds the site), records
`<stage> <sha>` in `slay-my-stats-validated` in the git directory, and exits 0 so git updates the ref. A
plain `git push` to main or gamma, not started by ship.py (which sets SHIP_ORCHESTRATED=1), is refused
with `use: python tools/golive.py <branch>`. Nothing live is written before git has taken the ref, so a
rejected push (the remote moved, "cannot lock ref") can no longer leave a stage serving a commit that never
landed. ship.py then runs `deploy.py --stage <stage> --ref <sha> --shipped`: it takes the deploy lock,
re-reads the branch with `git ls-remote`, and if it no longer points at the sha prints
`stale: <branch> is now <sha>; that push deploys it` and exits 0 without writing; otherwise it runs the
live steps below from an export of that exact sha (skipping the browser checks the push already passed)
and ends with `Deployed <sha7>.`. By hand, with no hook involved:

    infra\\.venv\\Scripts\\python.exe tools/deploy.py

Steps:
  0. Check site/pages/ file names, since the stack routes a URL per page.
  1. `cdk diff`. Output naming a circular dependency between resources fails the validation (the diff
     only warns, and `cdk deploy` then fails). If the stack changed, print the diff and ask y/N before
     `cdk deploy`. No changes -> skip straight to the site. The validation's diff is kept (outcome, text,
     account/region/stack, and a copy of the synthesized cloud assembly in the main checkout's
     `local_data/diff-assembly/<stage>/`, one per stage) in `slay-my-stats-diff-record` in the git directory.
     The live phase reuses it, skipping its own `cdk diff`, only when ALL hold: same stage and commit, same
     account/region/stack, at most 30 minutes old, the assembly still intact, nothing deployed since (every
     live deploy, `--feedback-table` and `--edge-alarms` stamp `slay-my-stats-last-deploy`), and the outcome
     was unambiguous (a diff that failed or printed no clear summary is never kept). Reused with no changes:
     `cdk diff` and `cdk deploy` are skipped ("reused validation diff"). Reused with changes: the kept diff is
     printed, the same y/N is asked, and `cdk deploy --app <saved assembly>` deploys it without synthesizing
     again. Any other case runs a fresh diff and a normal `cdk deploy`. Prod's validation diff always runs.
     Gamma's `cdk deploy` uses `--method=direct` (no change set); prod's does not.
  A live deploy runs the gates and then the site's checks and build (the art, game-data, ingest-bundle and
     dist/ checks, `build_site.py`, the browser checks) before `cdk diff` and `cdk deploy`, so a refusal there
     leaves the stage as it was. The bundle check reads INGEST_BUNDLE_FILES from the deployed commit's copy of
     this file.
  1b. Before the build: tools/refresh_fight_demand.py pulls the live rating cutoffs into the main checkout's
     fight_demand.json (the build's fallback copy). A failed refresh warns if that file is under 3 days old,
     else stops the deploy; build_site.py itself refuses a file older than 3 days.
  2. After `cdk deploy`: upload only changed site files and art. Site files are compared
     with top-level S3 objects. Art is compared with the stage's content manifest. Art goes first, then
     the site files that pages point to, then HTML and asset-manifest.json (index.html after the
     other pages), then build.json, so a page is
     never live before its files and build.json never names a commit whose pages aren't up.
  3. Prod only: CloudFront invalidation of the uploaded paths that keep their
     name (index.html, the manifest, art; /* past ten of them). Content-hashed
     files are new names, never cached, so they're left out. Gamma's CloudFront
     caches nothing, so it never invalidates. The first 1,000 paths a month are
     free, across both stages. Before prod uploads a site file under a kept name, its path is written to
     `slay-my-stats-prod-pending-invalidation` in the git directory, removed only once the invalidation
     succeeds. A deploy that died in between leaves it, and the next one invalidates those paths too
     (its retry sees identical files and would otherwise skip them). An unreadable record means /*.
     Art needs no record: its manifest is saved only after the invalidation, so a retry sends it again.
  2b. Before the upload, `build.json` is written into dist/: `{"commit", "deployed", "stage", "dirty"}`, the
     commit the site was built from (HEAD when the working tree is deployed; dirty is true only if tracked
     files there have uncommitted changes, false for an exported commit). It is the only record on the served site of which commit it is, and tools/whats_at.py live reads it.
     It is sent `no-cache` and, being a fixed name that changes every deploy, goes into the prod invalidation.

Neither upload re-sends a file whose bytes didn't change, so a new
Cache-Control value won't reach what's already up there. Push it to the whole
bucket by hand, once, with `tools/deploy.py --reheader`.

There is no test site: `--stage` takes only `prod`, and any other value (`--stage=gamma` included) is refused
before anything runs.

`--reheader` takes `--stage` too. `DEPLOY_YES=1` skips the y/N on gamma's stack changes, so
it can run with nobody at the terminal. Production only skips it for `DEPLOY_YES=prod`, a
value nothing sets by accident: the prompt reads the console, so without it a push run by
an agent or an editor just stalls there. `DEPLOY_NONINTERACTIVE=1` (set by `tools/ship.py`) or `CLAUDECODE=1` (set by Claude Code) makes every y/N exit 2 at once, naming the command that answers it, instead of waiting.
Each timed step prints `::step <name> start` and `::step <name> end <status>` lines for ship.py's watchdog.

After the stack step, the ingest Function URL gets an empty POST. Any answer below 500 means the
function started (it answers 404 there: uploads come through /auth/upload, the mod through /mod); a 5xx or no answer fails the
deploy before the site goes up, which is how a bundle that crashes on import (a 502 for every
upload from the mod) gets caught on gamma rather than found in the mod's log.

After smoke checks, a changed parser version, log reading (DERIVATION_VERSION) or known-ID list triggers a profile and stats rebuild.
A newer parser alone (log reading and stats layout unchanged) rebuilds nothing: the marker records that a patch
is owed (patch_only), unless --allow-rebuild "<reason>" is given.
Each stage records the inputs of its last successful rebuild in its own data bucket. A failure
warns and leaves the previous marker in place so the next deploy retries.
With --rollback (tools/ship.py passes it for an older commit) stored runs are never rebuilt. Before anything is
switched the marker is flagged (a marker that can't be read or written refuses the rollback), and after the deploy
the stats are recounted; a failed recount warns. When the marker already matches the commit and the branch tip has
its PARSER_VERSION and DERIVATION_VERSION, the marker is left alone and nothing is recounted. The next forward deploy
of a flagged stage rebuilds every profile.

Production only deploys a commit that gamma has already deployed and passed that check on. A
successful gamma deploy of a commit writes it to `slay-my-stats-gamma-ok` inside the git directory
(shared by worktrees); a prod deploy of any other commit stops. `DEPLOY_SKIP_GAMMA=1` overrides it for
a hotfix. A prod deploy writes `slay-my-stats-prod-ok` the same way, after its last step (`release.py run`
needs it before it counts prod as live). A live deploy removes its stage's file when it starts.

A push deploys the pushed commit, not whatever the checkout holds: the commit is exported with
`git archive` to the main checkout's `local_data/deploy-build/` and built there, borrowing the main
checkout's ignored inputs (the infra venv, `infra/cdk.context.json`, the game art and data). So a push
can go from any worktree, and no checkout has to be clean or on that commit. By hand, `--ref <commit>`
does the same; without `--ref` the working tree is deployed as it is, uncommitted changes and all.

    infra\\.venv\\Scripts\\python.exe tools/deploy.py --stage prod --ref origin/main

Only one deploy runs at a time, of any stage or stack, across every checkout and worktree: each takes
`slay-my-stats-deploy.lock` in the git directory first, and a second one stops, saying who holds it,
from which commit and since when. A deploy that dies without releasing it (a closed terminal) leaves
it behind; after checking nothing is still deploying:

    infra\\.venv\\Scripts\\python.exe tools/deploy.py --lock-status
    infra\\.venv\\Scripts\\python.exe tools/deploy.py --break-lock

The feedback table both stages share (infra/slay_my_stats/feedback_stack.py) is its own stack, and
no push touches it. Deploy it by hand, with its diff and a y/N, only when that file changes:

    infra\\.venv\\Scripts\\python.exe tools/deploy.py --feedback-table

That records the commit in `slay-my-stats-feedback-ok` in the git directory. A push stops while the
file differs from what was last deployed, so a stage never ships code for a table that isn't there.

The alarms on prod's CloudFront metrics (infra/slay_my_stats/edge_alarms_stack.py) are a stack in
us-east-1, where CloudFront's metrics are. No push touches it either; deploy it by hand, with its
diff and a y/N, when that file changes:

    infra\\.venv\\Scripts\\python.exe tools/deploy.py --edge-alarms

Before anything is deployed, a push that changes run.py, `infra/lambda/` or `infra/tests/` (measured
from the commit the tests last passed on, kept in `slay-my-stats-tests-ok` in the git directory; unknown
means run) runs `python -m unittest` on each module in TEST_MODULES, as listed in the deployed commit's
own copy of this file (each in its own
process) with the infra venv's python on the build: the run.py help checks, the local-runs scan, the Lambda
tests and the derivation-version guard (it hashes the stored-log reading, derive_telemetry.py and fight_hp.py included). It streams to the deploy log, prints
`Tests: N passed`, and any failure, error or test that cannot load (a missing boto3 included) aborts
the push. There is no skip switch; a site-only push skips it, and prod skips it for the commit gamma
already passed.

A gamma deploy runs the browser checks (tools/ui_checks.py) its changes can reach, on the build, before
uploading, and only on the pages they can change. tools/ui_checks.py holds the table: each check (pop-ups,
overflow, keyboard, phone polish, image and load shifts, charts, mode fallback, thousands separators, Overview
stillness, the Partners pages, a script smoke check) with the pages it visits, its weight and argv, and
FILE_PAGES, the pages each script can change. The files changed since gamma's last pass pick the pages: a shared
file (the stylesheets, the build, the scripts every page loads) runs every check on every page, a file no list
names (or an unknown diff) does too and says "unmapped: <file>", and a changed js/ or site/ script also runs
the ~10 s smoke check. A check that takes --pages and --sizes is cut into jobs (by window size, then page) when
it would run over ~40 s. The jobs run side by side under a slot cap (the pop-up check takes three slots), each
with a timeout that kills its processes (counted as could not run); all finish, then their output prints in
table order and any failure stops the deploy. The printout names the checks and pages selected, the file that
picked each, the jobs, and the checks skipped. The same selection runs by hand:
`python tools/ui_checks.py --changed origin/gamma`, or `--all` (`--full-cls` adds the 6-minute layout-shift run)
for a nightly sweep. `DEPLOY_SKIP_POPUPS=1`, `DEPLOY_SKIP_PARTNERS=1` and `DEPLOY_SKIP_OVERFLOW=1` skip the
pop-up, Partners and all other checks.
The whole step is skipped ("ui checks skipped: only Lambda/doc/test files changed since <sha>") when gamma has a recorded clean pass on an
ancestor, only `infra/`, `docs/`, `*.md` and `tools/test_*.py` paths changed since it (moves and deletions count under both names; nothing
the site build reads is in that list) and the borrowed inputs match the pass's fingerprint. The pass is recorded in `slay-my-stats-ui-baseline`
in the git directory only after the selected checks all ran and passed (none skipped by DEPLOY_SKIP_*, none unrun), never after a skip or a failure; any doubt runs the checks.
Every step is timed. The end of a deploy, failed or not, prints a table of steps (status ok, failed,
warned or skipped, and seconds) and appends one JSON line to `local_data/deploy-timings.jsonl` in the
main checkout: stage, commit, source (commit export, clean working tree or dirty working tree), total, failed step, each step and
the skipped ones, with one row per browser-check job under "ui checks". A problem writing it only warns; it
never changes the deploy's result. Every step edge also prints `phase <step> start|end <status>, elapsed m:ss`
(time since the deploy began), and one line at 5:00 says which steps are still running.
The push validation runs the export and the page check first, then two lanes side by side, their output
prefixed `[infra] ` and `[site] ` (`::step` lines stay unprefixed): infra (ingest tests, `cdk diff`; the feedback-table and gamma gates run before both lanes)
and site (art check, site build, browser checks). The lanes share no written file (cdk writes cdk.out and its
bundle folders, the build writes dist/, which cdk never reads). A failure in one lets the other finish, then
the validation fails naming both; it is recorded as validated only when both pass. `--help` prints this text
and exits before touching anything.

`SKIP_DEPLOY=1 git push` (or `git push --no-verify`) still pushes with no validation and no deploy
(the hook only runs the secrets check): the way to land a branch without deploying it.
"""

import ast
import contextlib
import base64
import datetime
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import fnmatch
import hashlib
import importlib.metadata
import importlib.util
import io
import json
import mimetypes
import re
import os
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # tools/: ui_checks lives next to this file
import after_data_change  # noqa: E402
import ui_checks  # noqa: E402
import ui_closure  # noqa: E402

_HERE = Path(__file__).resolve().parent.parent
# SRC is where the code being deployed is built from; LOCAL holds the ignored inputs every build
# needs (the infra venv, infra/cdk.context.json, the game art and data). main() points LOCAL at the
# main checkout, and SRC at a fresh export when deploying a commit (see export_commit()).
SRC = _HERE
LOCAL = _HERE
# Production's names; use_stage() swaps in another stage's. They mirror what
# infra/slay_my_stats/slay_my_stats_stack.py names things per stage.
SITE_BUCKET = "slay-my-stats-site"
DOMAIN_NAME = "slay-my-stats.com"
STACK_NAME = "SlayMyStatsStack"
STAGES = {
    "prod": (SITE_BUCKET, DOMAIN_NAME, STACK_NAME),
    "gamma": ("slay-my-stats-gamma-site", "gamma.slay-my-stats.com", "SlayMyStatsGammaStack"),
}
# The data bucket each stage's profiles live in (infra/slay_my_stats/slay_my_stats_stack.py).
# The shared feedback table's stack and the one file that defines it.
FEEDBACK_STACK = "SlayMyStatsFeedbackStack"
FEEDBACK_STACK_FILE = "infra/slay_my_stats/feedback_stack.py"
# The us-east-1 alarms on prod's CloudFront metrics.
EDGE_ALARMS_STACK = "SlayMyStatsEdgeAlarmsStack"
DATA_BUCKETS = {"prod": "slay-my-stats-data", "gamma": "slay-my-stats-gamma-data"}
PROFILE_REBUILD_KEY = "analytics/deploy/profile-rebuild.json"
ART_MANIFEST_KEY = "analytics/deploy/art-manifest.json"
# Pushing one of these branches validates its stage (see check_pre_push); tools/ship.py then deploys it.
DEPLOY_BRANCHES = {"main": "prod", "gamma": "gamma"}
# One deploy at a time, across every checkout and worktree: this file in the git directory they share.
LOCK_NAME = "slay-my-stats-deploy.lock"
# Past this, the holder has most likely died without releasing it. Still never taken over on its
# own (a long cdk deploy is possible); the refusal just says so and points at --break-lock.
LOCK_STALE_MINUTES = 60
# A deployed commit is built here, under the main checkout (gitignored, and on its drive).
EXPORT_DIR = Path("local_data") / "deploy-build"
# Ignored top-level entries of the main checkout that an export does NOT borrow: outputs, caches
# and scratch rather than inputs. Everything else ignored at the top (the art folders and the game
# data JSONs) is linked or copied in, so a new data file needs no change here.
NOT_INPUTS = {"dist", "local_data", "output", "__pycache__", ".playwright-mcp", "cdk.out"}
# Mirrors the root-absolute art paths build_site.py's catalog points at.
BAKED_ART_DIRS = ("card_final", "card_portraits", "node_icons", "relic_images", "potion_images",
                  "event_images", "enchantment_images", "ui_icons", "thumbs",
                  "game_art")   # game_art: per-build art named by content hash (tools/game_builds.py)
# Ignored per-build game data the bundling and site build read (tools/game_builds.py): one catalog
# snapshot per build. Named here because an older main checkout may lack the commit's ignore rule.
GAME_DATA_DIRS = ("game_builds",)
# Ignored inputs an export must hold, or the build fails far from the cause: (path, what reads it).
REQUIRED_INPUTS = (("infra/cdk.context.json", "cdk"), ("card_data.json", "build_site.py"),
                   ("card_final", "build_site.py"), ("game_builds", "IngestFunction bundling, build_site.py"),
                   ("game_ids.json", "IngestFunction bundling (tools/build_run_ids.py)"))
COMMITTED_ART_DIRS = ("encounter_art",)
ART_DIRS = (*BAKED_ART_DIRS, *COMMITTED_ART_DIRS)
ZERO_SHA = "0" * 40

# Art is the bulk of what the site serves -- one Run Detail session pulls a few
# hundred card faces and relic images -- and it changes only when the game does.
# Without a Cache-Control header the browser just guesses, and re-asks
# CloudFront for art it already has, which is the site's largest source of
# requests. 30 days takes almost all of those repeat requests away while
# keeping the blast radius small: art filenames aren't content-hashed, so a
# re-baked card is stale for returning visitors until their copy expires, and a
# month is short enough to ride out after a patch without renaming every file.
# A CloudFront invalidation clears the edge but never a browser's own cache.
ART_CACHE_CONTROL = "public, max-age=2592000"

# The dist/ files that aren't content-hashed (index.html, the manifest and the
# previews; the fonts get the art's 30 days, see dist_cache_control) can change with a deploy, so browsers get five minutes: enough that
# moving around the site doesn't re-ask for 600 KB of script and catalog, short
# enough that a deploy reaches someone already on the site almost at once.
# HTML is the entry point, so browsers always check it (a 304 when unchanged).
# s-maxage is for CloudFront alone: every prod deploy invalidates what it uploads,
# so the edge can hold a file for a day rather than going back to S3 every
# five minutes -- or on every single request, for the HTML.
DIST_CACHE_CONTROL = "public, max-age=300, s-maxage=86400"
HTML_CACHE_CONTROL = "public, max-age=0, must-revalidate, s-maxage=86400"
# build.json says which commit is being served, so a stale copy would give a wrong answer: browsers and
# CloudFront both revalidate it on every request, and every prod deploy invalidates it.
BUILD_STAMP_NAME = "build.json"
BUILD_STAMP_CACHE_CONTROL = "no-cache"

# What reheader() stamps back on, by extension: everything build_site.py writes
# to dist/, and the two image types the art folders hold.
CONTENT_TYPES = {
    ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".json": "application/json",
    ".png": "image/png", ".webp": "image/webp", ".woff2": "font/woff2", ".txt": "text/plain",
}
ART_EXTENSIONS = [".png", ".webp"]


# build_site.py names app, catalog, boot and the CSS/JS after a hash of their
# content (app.3fa91c20ab.js), so one name is one file forever: a year, immutable.
HASHED_CACHE_CONTROL = "public, max-age=31536000, immutable"
_HASHED_KEY = re.compile(r"\.[0-9a-f]{10}\.(js|css|json)$")


def dist_cache_control(key: str) -> str:
    if key == BUILD_STAMP_NAME:
        return BUILD_STAMP_CACHE_CONTROL
    if _HASHED_KEY.search(key):
        return HASHED_CACHE_CONTROL
    # The fonts are not hashed but change about as often as the art does: 30 days, like it.
    if key.endswith(".woff2"):
        return ART_CACHE_CONTROL
    return HTML_CACHE_CONTROL if key.endswith(".html") else DIST_CACHE_CONTROL


TIMINGS_FILE = Path("local_data") / "deploy-timings.jsonl"
_SYNTH_TIME = re.compile(r"Synthesis time:\s*([\d.]+)s")


def fmt_duration(seconds: float) -> str:
    """12.3s, or 2m05.3s from a minute up."""
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, rest = divmod(seconds, 60)
    return f"{int(minutes)}m{rest:04.1f}s"


def fmt_clock(seconds: float) -> str:
    """m:ss, for elapsed time in progress lines."""
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes}:{rest:02d}"


def step_event(name: str, edge: str, status: str = "", elapsed: float | None = None) -> None:
    """Print a `::step <name> start` or `::step <name> end <status>` line, which tools/ship.py reads to
    know which step a deploy is in. Names have no spaces in the line: they are joined with underscores.
    With `elapsed` (seconds since the deploy began) a `phase <name> start|end <status>, elapsed m:ss` line
    follows, for a person reading the log."""
    line = f"::step {name.replace(' ', '_')} {edge}" + (f" {status}" if status else "")
    with contextlib.suppress(Exception):  # a closed stdout must not fail a deploy
        print(line, flush=True)
        if elapsed is not None:
            print(f"phase {name} {edge}" + (f" {status}" if status else "") + f", elapsed {fmt_clock(elapsed)}", flush=True)


class Step:
    """What a timed step can say about itself: it warned, or it was skipped."""

    def __init__(self, row: dict):
        self._row = row

    def warn(self, note: str = "") -> None:
        self._row["status"] = "warned"
        if note:
            self._row["note"] = note

    def skip(self, note: str = "") -> None:
        self._row["status"] = "skipped"
        if note:
            self._row["note"] = note

    def note(self, note: str) -> None:
        self._row["note"] = note


class Timings:
    """Times each deploy step with a monotonic clock. Rows are flat, in the order steps began;
    a row's status is ok, failed, warned or skipped. Safe to use from the validation's two lane threads."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._start = clock()
        self._lock = threading.RLock()
        self.rows: list[dict] = []
        self.active: list[str] = []   # the steps begun and not yet ended, in the order they began

    def elapsed(self) -> float:
        return self._clock() - self._start

    @contextlib.contextmanager
    def step(self, name: str, *, warn_on: tuple = ()):
        """Time the block. An exception marks it failed, or warned when it is one of `warn_on`:
        the types the caller carries on past, as the profile rebuild does. It always propagates."""
        row = {"step": name, "status": "ok", "seconds": 0.0, "note": ""}
        with self._lock:
            self.rows.append(row)
            self.active.append(name)
        began = self._clock()
        step_event(name, "start", elapsed=self.elapsed())
        try:
            yield Step(row)
        except BaseException:
            row["status"] = "warned" if isinstance(sys.exc_info()[1], warn_on) else "failed"
            raise
        finally:
            row["seconds"] = round(self._clock() - began, 3)
            with self._lock:
                self.active.remove(name)
            step_event(name, "end", row["status"], elapsed=self.elapsed())

    def add(self, name: str, seconds: float, *, within: str, note: str = "", status: str = "ok") -> None:
        """A figure read from a tool's own output, already counted in the step `within`."""
        with self._lock:
            self.rows.append({"step": name, "status": status, "seconds": round(seconds, 3), "note": note, "within": within})

    def skipped(self, name: str, note: str = "") -> None:
        """A step that did not run, so the table and the record say so."""
        with self._lock:
            self.rows.append({"step": name, "status": "skipped", "seconds": 0.0, "note": note})

    def total(self) -> float:
        return round(self._clock() - self._start, 3)

    def failed_step(self) -> str | None:
        with self._lock:
            return next((r["step"] for r in self.rows if r["status"] == "failed"), None)

    def table(self, title: str = "") -> str:
        with self._lock:
            rows = [dict(r) for r in self.rows]
        width = max([len(r["step"]) + (3 if r.get("within") else 0) for r in rows] + [5])
        lines = [title] if title else []
        lines.append(f"{'step':<{width}}  {'status':<8}  {'time':>9}  note")
        for r in rows:
            name = ("  - " + r["step"]) if r.get("within") else r["step"]
            lines.append(f"{name:<{width}}  {r['status']:<8}  {fmt_duration(r['seconds']):>9}  {r['note']}".rstrip())
        lines.append(f"{'total':<{width}}  {'':<8}  {fmt_duration(self.total()):>9}")
        return "\n".join(lines)

    def record(self, stage: str, commit: str | None, source: str) -> dict:
        with self._lock:
            rows = [dict(r) for r in self.rows]
        return {
            "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "stage": stage, "commit": commit, "source": source,
            "total_s": self.total(), "failed_step": self.failed_step(),
            "steps": rows,
            "skipped": [r["step"] for r in rows if r["status"] == "skipped"],
        }


TIMINGS = Timings()
CURRENT_COMMIT: str | None = None  # what main() is deploying, for the commands prompts name


def report_timings(timings: Timings, stage: str, commit: str | None, source: str, path: Path) -> None:
    """Print the table and append one JSON line. Nothing here may change the deploy's exit code."""
    try:
        if not timings.rows:
            return
        print("\n" + timings.table(f"Deploy timings ({stage}, {commit[:7] if commit else 'no commit'}, {source})"), flush=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(timings.record(stage, commit, source)) + "\n")
    except Exception as e:  # noqa: BLE001 -- a logging failure is only a warning
        with contextlib.suppress(Exception):  # the warning itself must not raise either (closed or broken stderr)
            print(f"Warning: could not record deploy timings ({type(e).__name__}).", file=sys.stderr)


# ---- the validation's two lanes ----

_lane = threading.local()   # .name is the lane the current thread runs, unset elsewhere
CANCEL = threading.Event()  # set when the validation is interrupted: no new child starts
_children: set = set()      # the commands run() has started and not seen finish
_children_lock = threading.Lock()


def kill_children() -> None:
    """End every command a lane has running, with what each started: the browser checks' jobs too."""
    with _children_lock:
        procs = list(_children)
    for proc in procs:
        ui_checks.kill_tree(proc)
    ui_checks.kill_all()


def current_lane() -> str | None:
    return getattr(_lane, "name", None)


class LanePrefixer:
    """Wraps a text stream while lanes run. A line written from a lane thread gets a `[lane] ` prefix and is
    written whole, so two lanes never mix within a line. A `::step` line stays unprefixed at the start of its
    line, since tools/ship.py reads it from there. Other threads write straight through."""

    def __init__(self, base, lock: threading.Lock | None = None):
        self._base = base
        self._lock = lock or threading.Lock()
        self._pending = threading.local()   # a lane thread's unfinished line

    def write(self, text: str) -> int:
        lane = current_lane()
        if lane is None:
            with self._lock:
                return self._base.write(text)
        buf = getattr(self._pending, "text", "") + text
        *lines, rest = buf.split("\n")
        self._pending.text = rest
        if lines:
            with self._lock:
                for line in lines:
                    self._base.write((line if line.startswith("::step ") else f"[{lane}] {line}") + "\n")
        return len(text)

    def flush(self) -> None:
        with self._lock:
            self._base.flush()

    def finish_line(self) -> None:
        """Write a lane thread's unfinished last line (a prompt, a progress dot) with its newline."""
        rest = getattr(self._pending, "text", "")
        if rest:
            self._pending.text = ""
            with self._lock:
                self._base.write(f"[{current_lane()}] {rest}\n")

    def __getattr__(self, name):
        return getattr(self._base, name)


def _join_all(threads) -> None:
    """Wait for the threads in short turns, so the main thread can take a Ctrl+C."""
    while any(t.is_alive() for t in threads):
        for t in threads:
            t.join(0.2)


def run_lanes(lanes: dict) -> None:
    """Run each lane (name -> function) in its own thread, output prefixed with its name, and wait for all of
    them: a lane that fails never stops another half way (a killed `cdk diff` is no verdict). Afterwards every
    lane's failure is printed and a DeployError names them all; a SystemExit (a prompt nobody can answer) or an
    unexpected error from a lane is re-raised as it was, after the others are printed. A Ctrl+C ends every
    running command and waits for the lanes to stop before it propagates, so the export and the lock outlive them."""
    outcomes: dict = {}
    real_out, real_err = sys.stdout, sys.stderr
    out = LanePrefixer(real_out)
    err = LanePrefixer(real_err, out._lock)   # one lock: a line from either stream is never split by the other
    sys.stdout, sys.stderr = out, err
    CANCEL.clear()
    ui_checks.CANCEL.clear()

    def work(name, fn):
        _lane.name = name
        try:
            fn()
            outcomes[name] = None
        except BaseException as e:  # noqa: BLE001 -- reported below, once every lane has finished
            outcomes[name] = e
        finally:
            for stream in (out, err):
                stream.finish_line()
            _lane.name = None

    threads = [threading.Thread(target=work, args=(name, fn), name=f"lane-{name}") for name, fn in lanes.items()]
    try:
        for t in threads:
            t.start()
        try:
            _join_all(threads)
        except KeyboardInterrupt:
            CANCEL.set()
            ui_checks.CANCEL.set()
            kill_children()
            while any(t.is_alive() for t in threads):
                kill_children()   # one a lane started just before the flag was seen
                for t in threads:
                    t.join(0.2)
            raise
    finally:
        sys.stdout, sys.stderr = real_out, real_err
        CANCEL.clear()
        ui_checks.CANCEL.clear()
    failed = {name: e for name, e in outcomes.items() if e is not None}
    if not failed:
        return
    raised = next((e for e in failed.values() if isinstance(e, SystemExit)), None) \
        or next((e for e in failed.values() if not isinstance(e, DeployError)), None)
    if raised is not None:
        for name, other in failed.items():
            if other is not raised:
                print(f"Lane {name} failed too: {other}", file=sys.stderr, flush=True)
        raise raised
    raise DeployError("; ".join(f"{name} lane: {e}" for name, e in failed.items()))


class FiveMinuteMark:
    """Once, at five minutes of elapsed time, say what is still running. `check()` is the whole logic, so a
    test drives it with a fake clock; `start()` runs it on a daemon thread that polls once a second."""

    AT_S = 300

    def __init__(self, timings: Timings, at: float = AT_S, poll: float = 1.0):
        self._timings, self._at, self._poll = timings, at, poll
        self._done = threading.Event()
        self.said = False

    def check(self) -> bool:
        """Print the line if the mark has passed and it has not been printed yet. True once printed."""
        if self.said or self._timings.elapsed() < self._at:
            return self.said
        self.said = True
        with self._timings._lock:
            running = list(self._timings.active)
        # One write ending in a newline: a `::step` line from a lane cannot land inside it.
        sys.stdout.write(f"{int(self._at // 60)}-minute mark: running {', '.join(running) or 'no step (between steps)'}, "
                         f"elapsed {fmt_clock(self._at)}\n")
        sys.stdout.flush()
        return True

    def start(self) -> None:
        def watch():
            while not self._done.wait(self._poll):
                if self.check():
                    return
        threading.Thread(target=watch, name="five-minute-mark", daemon=True).start()

    def stop(self) -> None:
        self._done.set()


class DeployError(Exception):
    pass


class BackfillFailed(DeployError):
    """The log-reading backfill did not finish: unlike the other rebuilds, it fails the deploy."""


def set_stage(stage: str) -> None:
    """Point the deploy at a stage's bucket, domain and stack."""
    global SITE_BUCKET, DOMAIN_NAME, STACK_NAME
    SITE_BUCKET, DOMAIN_NAME, STACK_NAME = STAGES[stage]


# Every argument deploy.py reads, besides --stage, --ref and --allow-rebuild, which take a value.
PLAIN_FLAGS = frozenset(("-h", "--help", "--pre-push", "--lock-status", "--break-lock", "--live-check", "--preflight",
                         "--feedback-table", "--edge-alarms", "--reheader", "--shipped", "--rollback",
                         "--allow-unfinished-rebuild"))


def use_stage(argv) -> str:
    """Point the deploy at prod, the only stage there is, after reading every argument. Anything not recognised
    (`gamma`, `-stage`, `--ref=<sha>`) is refused: ignored, it would leave a prod deploy of the working tree.
    Positionals pass only with --pre-push, where the hook gives the remote's name and URL."""
    args = iter(enumerate(argv[1:], 1))
    for i, arg in args:
        value = argv[i + 1] if i + 1 < len(argv) else ""
        if arg == "--stage" or arg.startswith("--stage="):
            ok = (value if arg == "--stage" else arg.partition("=")[2]) == "prod"
        elif arg in ("--ref", "--allow-rebuild"):
            ok = True   # use_ref and rebuild_reason judge the value
        else:
            ok = arg in PLAIN_FLAGS or ("--pre-push" in argv and not arg.startswith("-"))
        if not ok:
            raise DeployError(f"--stage takes only prod; there is no test site (not accepted: {arg})")
        if arg in ("--stage", "--ref", "--allow-rebuild") and value and not value.startswith("--"):
            next(args)
    set_stage("prod")
    return "prod"


_SECRET_KEY = re.compile(r"key|secret|token|password", re.I)
SECRET_MIN_LEN = 16


def context_secrets(*files: Path) -> list[str]:
    """The secret-looking values of cdk.context.json: strings of 16+ characters under a key naming a key, secret,
    token or password. Longest first. A `cdk diff` can print them (the gamma gate's inline code holds one)."""
    found: set[str] = set()

    def walk(value, secret: bool):
        if isinstance(value, dict):
            for k, v in value.items():
                walk(v, secret or bool(_SECRET_KEY.search(str(k))))
        elif isinstance(value, list):
            for v in value:
                walk(v, secret)
        elif secret and isinstance(value, str) and len(value) >= SECRET_MIN_LEN:
            found.add(value)

    for f in files:
        try:
            walk(json.loads(f.read_text(encoding="utf-8-sig")), False)
        except (OSError, ValueError):
            continue
    return sorted(found, key=len, reverse=True)


def redact(text: str, secrets: list[str]) -> str:
    for value in secrets:
        text = text.replace(value, "***")
    return text


def run(args, *, cwd=None, env=None, capture=False, stream=False) -> subprocess.CompletedProcess:
    """
    Run a command with stdin detached (in pre-push, stdin is git's ref list).
    capture: collect output silently (printed only on failure).
    stream: print output live as it arrives and also collect it, for slow
    steps whose output the caller still needs (such as cdk diff), so the
    push doesn't sit silent for minutes.
    In a validation lane every command streams (a child writing straight to the console could not carry
    the lane's prefix), except a captured one, which prints only on failure.
    """
    in_lane = current_lane() is not None
    if in_lane and not capture:
        stream = True
    cwd = SRC if cwd is None else cwd
    exe = shutil.which(args[0])
    if exe is None:
        raise DeployError(f"'{args[0]}' is not on PATH")
    print("$", " ".join(args), flush=True)
    # cdk output is redacted before it is printed, returned or saved.
    secrets = (context_secrets(SRC / "infra" / "cdk.context.json", LOCAL / "infra" / "cdk.context.json")
               if args[0] == "cdk" else [])
    if stream or in_lane:
        if CANCEL.is_set():
            raise DeployError("cancelled")
        kw = {} if sys.platform == "win32" else {"start_new_session": True}
        proc = subprocess.Popen(
            [exe, *args[1:]], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", **kw,
        )
        with _children_lock:
            _children.add(proc)
        try:
            if CANCEL.is_set():   # the interrupt came between the check and the start
                ui_checks.kill_tree(proc)
            lines = []
            for line in proc.stdout:
                line = redact(line, secrets)
                if stream:
                    print(line, end="", flush=True)
                lines.append(line)
            result = subprocess.CompletedProcess(proc.args, proc.wait(), "".join(lines), "")
        finally:
            with _children_lock:
                _children.discard(proc)
    else:
        result = subprocess.run(
            [exe, *args[1:]], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
            capture_output=capture, text=True, encoding="utf-8", errors="replace",  # cdk prints ✨ and └─
        )
    if result.returncode != 0:
        if capture:
            print(redact(result.stdout + result.stderr, secrets))
        raise DeployError(f"{args[0]} exited with {result.returncode}")
    return result


def git(*args, cwd=None) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd or _HERE, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    ).stdout.strip()


def noninteractive() -> bool:
    """No operator can answer: DEPLOY_NONINTERACTIVE=1 (set by tools/ship.py), or CLAUDECODE=1, which Claude
    Code sets in every command it runs, so a Claude-launched push fails fast wherever the session started."""
    return os.environ.get("DEPLOY_NONINTERACTIVE") == "1" or os.environ.get("CLAUDECODE") == "1"


def ask(question: str, rerun: str = "") -> bool:
    """
    y/N from the terminal itself, since stdin belongs to git in pre-push.
    No terminal (e.g. pushing from an editor's git UI) counts as "no".
    Under DEPLOY_NONINTERACTIVE=1 nobody can answer, so it stops at once (exit 2) and says
    what to run instead (`rerun`) rather than waiting on a prompt nobody sees.
    """
    if noninteractive():
        print(f"::prompt {question}", flush=True)
        print(f"Needs an answer: {question} Not asking (non-interactive: DEPLOY_NONINTERACTIVE=1 or CLAUDECODE=1). Rerun with: "
              f"{rerun or 'a human at the console'}", file=sys.stderr, flush=True)
        print(f"Needs an answer. Rerun with: {rerun or 'a human at the console'}", flush=True)
        raise SystemExit(2)
    tty = "CONIN$" if os.name == "nt" else "/dev/tty"
    try:
        with open(tty, "r") as con:
            print(f"{question} [y/N] ", end="", flush=True)
            return con.readline().strip().lower() in ("y", "yes")
    except OSError:
        print(f"{question} -- no terminal to answer on, treating as no.")
        return False


def check_pre_push(ref_lines) -> str | None:
    """
    Decide from git's pre-push stdin what this push deploys: the stage
    DEPLOY_BRANCHES names for the branch being pushed and the commit going up,
    or None when it is neither branch. The commit is built from an export, so
    the checkout it is pushed from needn't be on it or clean.
    """
    pushed = {}
    for line in ref_lines:
        parts = line.split()
        if len(parts) == 4 and parts[1] != ZERO_SHA and parts[2].startswith("refs/heads/"):
            branch = parts[2].removeprefix("refs/heads/")
            if branch in DEPLOY_BRANCHES:
                pushed[branch] = parts
    if not pushed:
        return None
    if len(pushed) > 1:
        raise DeployError(f"pushing {' and '.join(pushed)} in one go -- push them one at a time, "
                          "since each push deploys its stage")

    (branch, (_, local_sha, _, remote_sha)), = pushed.items()
    # gamma gets pointed at whatever is being tried next, so a forced push is
    # normal there, and the hook can't tell one from a push git will reject.
    if branch == "main" and remote_sha != ZERO_SHA:
        ff = subprocess.run(["git", "merge-base", "--is-ancestor", remote_sha, local_sha],
                            cwd=_HERE, stdin=subprocess.DEVNULL, capture_output=True)
        if ff.returncode != 0:
            raise DeployError("not a fast-forward of origin/main (fetch first) -- the push would be rejected after deploying")
    return DEPLOY_BRANCHES[branch], local_sha


def use_ref(argv) -> str | None:
    """The commit `--ref <commit, branch or tag>` names, or None to deploy the working tree."""
    if "--ref" not in argv:
        return None
    i = argv.index("--ref")
    if i + 1 >= len(argv) or argv[i + 1].startswith("--"):
        raise DeployError("--ref takes a commit, branch or tag")
    sha = git("rev-parse", "--verify", "--quiet", argv[i + 1] + "^{commit}")
    if not sha:
        raise DeployError(f"--ref {argv[i + 1]}: no such commit here (git fetch first?)")
    return sha


def _venv_bin() -> Path:
    return LOCAL / "infra" / ".venv" / ("Scripts" if os.name == "nt" else "bin")


def _git_common() -> Path:
    common = Path(git("rev-parse", "--git-common-dir"))
    return common if common.is_absolute() else (_HERE / common).resolve()


def main_checkout() -> Path:
    """The checkout the git directory belongs to, where the ignored inputs live for every worktree."""
    common = _git_common()
    return common.parent if common.name == ".git" and common.parent.is_dir() else _HERE


# ---- one deploy at a time ----

_lock_held: Path | None = None


def _read_lock(f: Path) -> dict:
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}  # gone, or its holder hasn't finished writing it


def _lock_age_minutes(info: dict) -> float | None:
    try:
        return (time.time() - float(info["since"])) / 60
    except (KeyError, TypeError, ValueError):
        return None


def describe_lock(info: dict) -> str:
    age = _lock_age_minutes(info)
    commit = info.get("commit") or ""
    return (f"{info.get('what', 'a deploy')} of {commit[:7] or 'a working tree'}, started "
            f"{info.get('started', '?')}" + (f" ({age:.0f} min ago)" if age is not None else "")
            + f", from {info.get('checkout', '?')} (pid {info.get('pid', '?')} on {info.get('host', '?')})")


@contextlib.contextmanager
def deploy_lock(what: str, commit: str | None):
    """Hold the deploy lock for the block; a second deploy anywhere in the repo stops instead."""
    global _lock_held
    f = _git_common() / LOCK_NAME
    info = {"what": what, "commit": commit, "started": time.strftime("%Y-%m-%d %H:%M:%S"),
            "since": time.time(), "checkout": str(_HERE), "pid": os.getpid(), "host": socket.gethostname()}
    try:
        fd = os.open(f, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        held = _read_lock(f)
        age = _lock_age_minutes(held)
        if age is not None and age > LOCK_STALE_MINUTES:
            hint = (f"It has held the lock for over {LOCK_STALE_MINUTES} minutes, so it most likely died. "
                    "Check nothing is still deploying, then: tools/deploy.py --break-lock")
        else:
            hint = "Wait for it to finish and try again (tools/deploy.py --lock-status shows it)."
        raise DeployError(f"another deploy is running: {describe_lock(held)}. {hint}")
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        json.dump(info, out)
    _lock_held = f
    try:
        yield
    finally:
        held = _read_lock(f)
        # Only ever remove our own lock, not one taken after a --break-lock.
        if held.get("pid") == info["pid"] and held.get("since") == info["since"]:
            with contextlib.suppress(FileNotFoundError):
                f.unlink()
        _lock_held = None


def lock_status(break_it: bool) -> None:
    f = _git_common() / LOCK_NAME
    if not f.exists():
        print("No deploy is running.")
        return
    print("Deploy lock held by: " + describe_lock(_read_lock(f)))
    if break_it:
        f.unlink()
        print("Lock removed.")


# ---- building a commit, not a checkout ----

def _is_link(p: Path) -> bool:
    """A symlink, or a Windows junction (which is_symlink() doesn't report before Python 3.12)."""
    if p.is_symlink():
        return True
    attrs = getattr(os.lstat(p), "st_file_attributes", 0)
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _link_dir(target: Path, link: Path) -> None:
    if os.name == "nt":
        # A junction needs neither admin rights nor developer mode, unlike a directory symlink.
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True)
        if r.returncode:
            raise DeployError(f"could not link {link} to {target}: {r.stdout}{r.stderr}".strip())
    else:
        link.symlink_to(target, target_is_directory=True)


def remove_export(out: Path) -> None:
    """Delete an export, unlinking its borrowed folders first so nothing is deleted through them."""
    if not out.exists():
        return
    assert out.name == EXPORT_DIR.name and out.parent.name == EXPORT_DIR.parent.name, out
    for child in out.iterdir():
        if _is_link(child):
            os.rmdir(child) if os.name == "nt" else child.unlink()
    shutil.rmtree(out)


def _reads_game_ids(out: Path) -> bool:
    """Whether the exported revision cuts run_ids.json, and so needs game_ids.json."""
    return (out / "tools" / "build_run_ids.py").is_file()


def _borrowed_candidates(local: Path, needed: tuple = ()):
    """The top-level names of the main checkout's ignored inputs an export borrows (art folders, the game
    data JSONs, game_builds, infra/cdk.context.json); the export links or copies those that exist."""
    listed = git("ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory", cwd=local)
    # An older main checkout may lack the commit's ignore rule for a new art folder.
    for entry in (*listed.split("\0"), *BAKED_ART_DIRS, *GAME_DATA_DIRS, *needed):
        if not entry:
            continue
        name = entry.rstrip("/")
        if ("/" in name and name != "infra/cdk.context.json") or name in NOT_INPUTS:
            continue
        yield name


def export_commit(commit: str) -> Path:
    """
    Write `commit`'s tracked files to LOCAL/EXPORT_DIR and borrow the main checkout's ignored
    inputs: folders as links (the art is thousands of files), files as copies, and
    infra/cdk.context.json, which cdk reads from its own folder. Returns the export.
    """
    out = LOCAL / EXPORT_DIR
    remove_export(out)  # a deploy that died part-way leaves one; the lock says no one is using it
    out.mkdir(parents=True)
    print(f"Build: exporting {commit[:7]} to {out}...", flush=True)
    tar = subprocess.run(["git", "archive", "--format=tar", commit], cwd=_HERE,
                         stdin=subprocess.DEVNULL, capture_output=True)
    if tar.returncode:
        raise DeployError("git archive failed: " + tar.stderr.decode(errors="replace").strip())
    with tarfile.open(fileobj=io.BytesIO(tar.stdout)) as t:
        t.extractall(out, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))

    borrowed = []
    for name in _borrowed_candidates(LOCAL, ("game_ids.json",) if _reads_game_ids(out) else ()):
        src, dst = LOCAL / name, out / name
        if dst.exists() or not src.exists():
            continue
        if src.is_dir():
            _link_dir(src, dst)
        else:
            shutil.copy2(src, dst)
        borrowed.append(name)
    print(f"Build: borrowed from {LOCAL}: {', '.join(sorted(borrowed)) or 'nothing'}")
    check_export_inputs(out)
    # The borrowed top-level game data is linked, not copied: confirm once more, now that the export
    # exists, that it is the newest stable snapshot and nothing changed it since the guard ran.
    check_top_level()
    return out


def check_export_inputs(out: Path) -> None:
    """Fail loudly, naming each one, when an ignored input the build reads is missing from the export."""
    missing = [f"{name} (read by {who})" for name, who in REQUIRED_INPUTS if not (out / name).exists()
               and (name != "game_ids.json" or _reads_game_ids(out))]
    games = out / "game_builds"
    if games.is_dir() and not any(games.glob("*.json")):
        missing.append("game_builds/*.json (no snapshots; read by IngestFunction bundling)")
    if (LOCAL / "game_art").is_dir() and not (out / "game_art").exists():
        missing.append("game_art (present in the main checkout, not borrowed)")
    if missing:
        raise DeployError("the export lacks ignored inputs the build reads:" + chr(10) + "  " + (chr(10) + "  ").join(missing))


def finish_export(out: Path) -> None:
    """Keep anything cdk added to the export's cdk.context.json (context lookups), then delete the export."""
    ctx, home = out / "infra" / "cdk.context.json", LOCAL / "infra" / "cdk.context.json"
    if ctx.exists() and home.exists() and ctx.read_bytes() != home.read_bytes():
        shutil.copy2(ctx, home)
        print(f"Note: cdk updated cdk.context.json; copied it back to {home}.")
    remove_export(out)


def _cdk_env() -> dict:
    # cdk.json runs `python app.py`; put the infra venv first so that resolves
    # to the interpreter with aws_cdk installed.
    venv_bin = _venv_bin()
    # The pick model's finished layer is cached in the main checkout, since every deploy builds
    # from a fresh export (build_pick_layer reads this; unset means no cache).
    cache = main_checkout() / "local_data" / "layer-cache"
    return {**os.environ, "PATH": f"{venv_bin}{os.pathsep}{os.environ['PATH']}",
            "SMS_PICK_LAYER_CACHE": str(cache)}


def rebuild_env():
    """The rebuild tools run from the export, so they are told where the main checkout's S3 cache is
    (tools/blob_cache.py)."""
    root = os.environ.get("SMS_BLOB_CACHE") or str(main_checkout().parent / "smst-s3-cache" / "blobs")
    return {**os.environ, "SMS_BLOB_CACHE": root}


def retry_config():
    """The same adaptive, 8-attempt S3 retries the rebuild tools use (handler.s3_client_config)."""
    from botocore.config import Config
    return Config(retries={"mode": "adaptive", "total_max_attempts": 8})


def note_synth_time(output: str, within: str) -> None:
    """cdk prints how long synthesis took (it includes bundling the Lambda layers); record it under
    the step that ran it, so synth is told apart from CloudFormation."""
    m = _SYNTH_TIME.search(output or "")
    if m:
        TIMINGS.add("cdk synth", float(m[1]), within=within)


def _infra_rerun() -> str:
    """The command that answers the infra y/N."""
    from ship import SHIP_USAGE
    return SHIP_USAGE


# ---- the validation's diff, kept for the live phase ----
# Validation (`--pre-push`) runs `cdk diff`; the live phase would run it again and then synthesize a second
# time for `cdk deploy`. So validation keeps its result in the git directory (shared by worktrees) and
# the synthesized cloud assembly under the main checkout's local_data/, one per stage. The live phase
# reuses them only when nothing could have changed since (see reusable_diff); any doubt is a fresh diff.
DIFF_RECORD_MAX_AGE_S = 30 * 60
DIFF_ASSEMBLY_DIR = Path("local_data") / "diff-assembly"
_DIFF_STACK_LINE = re.compile(r"Stack (\S+) \(aws://([^/\s)]+)/([^)\s]+)\)")
_DIFF_COUNT_LINE = re.compile(r"Number of stacks with differences:\s*(\d+)")


def _stage_of_stack() -> str | None:
    return next((k for k, v in STAGES.items() if v[2] == STACK_NAME), None)


def _diff_record_file() -> Path:
    return _git_common() / "slay-my-stats-diff-record"


def _last_deploy_file() -> Path:
    return _git_common() / "slay-my-stats-last-deploy"


def note_deploy_finished() -> None:
    """Stamp that a live deploy (any stage or stack) just finished, strictly later than the last stamp, so a
    validation diff recorded before it is never reused. Written even when the deploy failed part-way."""
    try:
        f = _last_deploy_file()
        prev = int(f.read_text(encoding="utf-8").strip() or 0) if f.exists() else 0
        f.write_text(str(max(time.time_ns(), prev + 1)), encoding="utf-8")
    except (OSError, ValueError) as e:
        print(f"Warning: could not stamp the deploy time ({e}); validation diffs are not reused.", file=sys.stderr)


def parse_diff_outcome(output: str) -> dict | None:
    """What a finished `cdk diff STACK` said, or None when it is not unambiguous: {"changed": bool,
    "account": ..., "region": ...}. Both the stack header (it names the account and region cdk resolved)
    and the summary count must be present and agree with the body."""
    head = next((m for m in _DIFF_STACK_LINE.finditer(output or "") if m[1] == STACK_NAME), None)
    count = _DIFF_COUNT_LINE.search(output or "")
    if not head or not count:
        return None
    n, none = int(count[1]), "There were no differences" in output
    if n == 0 and none:
        changed = False
    elif n >= 1 and not none:
        changed = True
    else:
        return None
    return {"changed": changed, "account": head[2], "region": head[3]}


_CYCLE_WARNING = re.compile(r"Circular Dependencies for resource\s+(\w+)")
_CYCLE_ERROR = re.compile(r"Circular dependency between resources:\s*\[([^\]]*)\]")


def find_circular_dependencies(output: str) -> list[str]:
    """Resources named by CloudFormation's circular-dependency text in cdk output (the diff's
    "Circular Dependencies for resource X" warning, or deploy's "Circular dependency between resources:
    [A, B]" error), in first-seen order; empty when the output has neither. cdk prints the warning but still
    exits 0, so validation looks at the text."""
    found: list[str] = []
    text = output or ""
    names = [m[1] for m in _CYCLE_WARNING.finditer(text)]
    for m in _CYCLE_ERROR.finditer(text):
        names += [n.strip() for n in m[1].split(",") if n.strip()]
    if not names and ("Circular Dependencies for resource" in text or "Circular dependency between resources" in text):
        names = ["(unparsed)"]
    for n in names:
        if n not in found:
            found.append(n)
    return found


def _assembly_problem(folder: Path, stack: str, template_sha: str | None) -> str | None:
    """Why a saved cloud assembly cannot be trusted, or None: manifest, the stack's template (unchanged since
    saved) and every asset its asset manifest names must exist inside the folder."""
    try:
        if not (folder / "manifest.json").is_file():
            return "no manifest.json"
        template = folder / f"{stack}.template.json"
        if not template.is_file():
            return "no template"
        if template_sha and hashlib.sha256(template.read_bytes()).hexdigest() != template_sha:
            return "template changed"
        assets = folder / f"{stack}.assets.json"
        if assets.is_file():
            for kind in ("files", "dockerImages"):
                for entry in json.loads(assets.read_text(encoding="utf-8")).get(kind, {}).values():
                    rel = entry.get("source", {}).get("path") or entry.get("source", {}).get("directory")
                    if rel and not (folder / rel).exists():
                        return f"asset missing: {rel}"
    except (OSError, ValueError, AttributeError) as e:
        return f"unreadable ({e})"
    return None


def current_aws_target() -> tuple[str, str] | None:
    """(account, region) the credentials in the environment resolve to, which is where cdk would deploy; None when unknown."""
    try:
        import boto3
        session = boto3.session.Session()
        account = session.client("sts").get_caller_identity()["Account"]
        return (account, session.region_name) if session.region_name else None
    except Exception:
        return None


def save_diff_record(output: str, commit: str | None) -> None:
    """After validation's `cdk diff`: keep its outcome, text and synthesized assembly for the live phase.
    Records nothing (and says why) unless the outcome is unambiguous. Never fails the validation."""
    stage = _stage_of_stack()
    if not (commit and stage):
        return
    try:
        outcome = parse_diff_outcome(output)
        if outcome is None:
            print("Infra: the diff outcome was not clear; the live phase will diff again.")
            return
        target = current_aws_target()
        if target != (outcome["account"], outcome["region"]):
            print("Infra: could not confirm the account/region; the live phase will diff again.")
            return
        src = SRC / "infra" / "cdk.out"
        dest = main_checkout() / DIFF_ASSEMBLY_DIR / stage
        template = src / f"{STACK_NAME}.template.json"
        if _assembly_problem(src, STACK_NAME, None):
            print("Infra: the synthesized assembly is not usable; the live phase will diff again.")
            return
        tmp = dest.with_name(stage + ".new")
        for d in (tmp, dest):
            if d.exists():
                shutil.rmtree(d)
        tmp.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, tmp)
        tmp.rename(dest)
        record = {"stage": stage, "commit": commit, "stack": STACK_NAME, "account": outcome["account"],
                  "region": outcome["region"], "changed": outcome["changed"], "diff": output,
                  "saved_ns": time.time_ns(), "assembly": str(dest),
                  "template_sha": hashlib.sha256(template.read_bytes()).hexdigest()}
        f = _diff_record_file()
        try:
            records = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        except ValueError:
            records = {}
        records[stage] = record
        f.write_text(json.dumps(records), encoding="utf-8")
        print(f"Infra: kept the diff and synthesized assembly for {commit[:7]} for the deploy.")
    except (OSError, shutil.Error) as e:
        print(f"Infra: could not keep the diff for the deploy ({e}); it will diff again.")


def reusable_diff(commit: str | None, now_ns: int | None = None) -> tuple[dict | None, str]:
    """The kept validation diff for this stage and commit when every condition holds, else (None, why not)."""
    stage = _stage_of_stack()
    if not (commit and stage):
        return None, "no commit or stage"
    try:
        f = _diff_record_file()
        rec = (json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}).get(stage)
        if not isinstance(rec, dict):
            return None, "no validation diff kept"
        if rec.get("stage") != stage or rec.get("commit") != commit:
            return None, "kept for another commit"
        if rec.get("stack") != STACK_NAME:
            return None, "kept for another stack"
        saved = int(rec["saved_ns"])
        age = ((now_ns if now_ns is not None else time.time_ns()) - saved) / 1e9
        if not 0 <= age <= DIFF_RECORD_MAX_AGE_S:
            return None, f"kept {age / 60:.0f} min ago (over {DIFF_RECORD_MAX_AGE_S // 60})"
        lf = _last_deploy_file()
        if lf.exists() and int(lf.read_text(encoding="utf-8").strip() or 0) >= saved:
            return None, "a deploy finished since it was kept"
        if not isinstance(rec.get("changed"), bool) or not isinstance(rec.get("diff"), str):
            return None, "outcome not clear"
        if current_aws_target() != (rec.get("account"), rec.get("region")):
            return None, "another account or region"
        problem = _assembly_problem(Path(rec.get("assembly", "")), STACK_NAME, rec.get("template_sha"))
        if problem:
            return None, f"saved assembly: {problem}"
        return rec, f"{age / 60:.0f} min old"
    except (OSError, ValueError, KeyError, TypeError) as e:
        return None, f"record unreadable ({e})"


def _deploy_args(assembly: str | None = None) -> list[str]:
    args = ["cdk", "deploy", STACK_NAME, "--require-approval", "never"]
    if assembly:
        args += ["--app", assembly]
    if STACK_NAME == STAGES["gamma"][2]:
        args += ["--method=direct"]   # gamma only: no change set to create and execute; prod keeps them
    return args


def deploy_infra(apply: bool = True) -> None:
    """Deploy the stack if it differs. With apply=False (the pre-push validation) only the diff runs:
    it is printed, and the stack is left alone for tools/ship.py to deploy after git has taken the push;
    the diff outcome and the synthesized assembly are kept (save_diff_record). The live phase reuses them
    when reusable_diff allows (same commit, account and stack, under 30 minutes, nothing deployed since):
    no second diff, and `cdk deploy` takes the saved assembly instead of synthesizing again."""
    env = _cdk_env()
    reused, why = reusable_diff(CURRENT_COMMIT) if apply else (None, "")
    assembly = None
    if reused:
        print(f"Infra: reusing the validation diff ({why}); no second cdk diff.", flush=True)
        TIMINGS.skipped("cdk diff", f"reused validation diff ({why})")
        output, assembly = reused["diff"], reused["assembly"]
        no_changes = not reused["changed"]
        output = redact(output, context_secrets(SRC / "infra" / "cdk.context.json", LOCAL / "infra" / "cdk.context.json"))
        if reused["changed"]:
            print(output)
    else:
        if apply and why != "no commit or stage":
            print(f"Infra: not reusing a validation diff ({why}).")
        print("Infra: comparing the stack with AWS (cdk diff, usually a minute or two)...", flush=True)
        with TIMINGS.step("cdk diff") as st:
            output = run(["cdk", "diff", STACK_NAME], cwd=SRC / "infra", env=env, stream=True).stdout
            note_synth_time(output, "cdk diff")
            if "There were no differences" in output:
                st.note("no changes")
        cycle = find_circular_dependencies(output)
        if cycle:
            raise DeployError("CloudFormation reports a circular dependency between resources (cdk deploy would "
                              "fail on it): " + ", ".join(cycle))
        no_changes = "There were no differences" in output
        if not apply:
            save_diff_record(output, CURRENT_COMMIT)
    if no_changes:
        print("Infra: no changes.")
        TIMINGS.skipped("cdk deploy", "no changes (reused validation diff)" if reused else "no changes")
        return
    if not apply:
        print("Infra: the stack differs; ship.py deploys it once the push has landed.")
        TIMINGS.skipped("cdk deploy", "validation only")
        return
    # DEPLOY_YES answers the question up front, for a run with nobody at the terminal.
    # Any value does it for gamma; production wants the word "prod", so a stray
    # DEPLOY_YES=1 left in the environment can't ship a production stack change.
    yes = os.environ.get("DEPLOY_YES", "")
    if (STACK_NAME == STAGES["gamma"][2] and yes) or (STACK_NAME == STAGES["prod"][2] and yes == "prod"):
        print(f"Infra: deploying these changes (DEPLOY_YES={yes}).")
    elif not ask("Deploy these infra changes?", _infra_rerun()):
        raise DeployError("infra deploy declined")
    try:
        with TIMINGS.step("cdk deploy"):
            out = run(_deploy_args(assembly), cwd=SRC / "infra", env=env, stream=True).stdout
            note_synth_time(out, "cdk deploy")
    finally:
        note_deploy_finished()


def version_in(src: str, name: str) -> re.Match | None:
    """The `NAME = <number>` line of a source file (run.py, handler.py)."""
    return re.search(rf"^{name} = (\d+)[ \t]*(?:#.*)?$", src, re.MULTILINE)


def profile_rebuild_inputs() -> dict:
    """Read the parser version and the stats layout, and generate the same known-ID list CDK packages.
    With --rollback a layout constant the older commit lacks counts as "-", so a release that added one
    can still be undone."""
    src = (SRC / "run.py").read_text(encoding="utf-8")
    version = version_in(src, "PARSER_VERSION")
    if version is None:
        raise DeployError("Could not read PARSER_VERSION from run.py")
    # The site-wide stats are only complete when counted from empty, and the pages hide
    # the "All players" columns of a total counted with an older layout (pickSlots, ...),
    # so changing the layout alone must trigger a recount too.
    handler_src = (SRC / "infra" / "lambda" / "ingest" / "handler.py").read_text(encoding="utf-8")
    layout = [version_in(handler_src, name)
              for name in ("PICK_SLOTS", "ASC_PICK_VERSION", "ACT_PICK_VERSION", "EVENTS_VERSION", "OFFERS_VERSION",
                           "SINCE_VERSION", "SHOP_VERSION")]
    if not all(layout) and "--rollback" not in sys.argv:
        raise DeployError("Could not read the stats layout (PICK_SLOTS, ASC_PICK_VERSION, ACT_PICK_VERSION, EVENTS_VERSION, OFFERS_VERSION, SINCE_VERSION, SHOP_VERSION) from handler.py")
    # How an event log is read into what a run publishes (per-floor numbers, records): a change
    # to that reading re-derives every run from its stored log, whether or not the parser moved.
    derivation = version_in(handler_src, "DERIVATION_VERSION")
    if derivation is None:
        raise DeployError("Could not read DERIVATION_VERSION from handler.py")
    known, builds = None, []
    if all((SRC / name).is_file() for name in ("card_data.json", "relic_data.json")):
        spec = importlib.util.spec_from_file_location("deploy_known_ids", SRC / "tools" / "build_known_ids.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        known = hashlib.sha256(json.dumps(mod.load(), separators=(",", ":")).encode()).hexdigest()
        # a commit from before known_builds (a rollback) lists none
        builds = sorted(getattr(mod, "known_builds", list)())
    return {"parser_version": int(version[1]), "stats_layout": ".".join(m[1] if m else "-" for m in layout)
            # which cards the since-last-change tallies cover follows card_versions.json
            + "." + hashlib.sha256((SRC / "card_versions.json").read_bytes() if (SRC / "card_versions.json").is_file() else b"").hexdigest()[:12]
            # and which builds' runs they count follows the builds with game data: a new one recounts
            + "." + hashlib.sha256(json.dumps(builds).encode()).hexdigest()[:12],
            "derivation": int(derivation[1]), "known_ids_sha256": known}


def _build_registry_module():
    """infra/lambda/ingest/builds.py, the registry the ingest Lambda keeps in the data bucket."""
    spec = importlib.util.spec_from_file_location("ingest_builds", SRC / "infra" / "lambda" / "ingest" / "builds.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sealed_builds() -> dict:
    """{version: Steam build id} for every game-data snapshot whose build_watch record (the local state
    file, written when the build was seen installed) has the Steam build id."""
    state = LOCAL / "local_data" / "build_watch" / "state.json"
    try:
        seen = json.loads(state.read_text(encoding="utf-8")).get("seen", {})
    except (OSError, ValueError):
        return {}
    snapshots = {p.stem for p in (LOCAL / "game_builds").glob("v*.json")}
    out = {}
    for entry in seen.values() if isinstance(seen, dict) else ():
        if not isinstance(entry, dict):
            continue
        version, bid = entry.get("version"), entry.get("steam_buildid")
        if version in snapshots and isinstance(bid, str) and bid.isdigit():
            out[version] = bid
    return out


class _RegistryStore:
    """The data bucket as builds.py's store: get(key) and a conditional put."""
    def __init__(self, s3, bucket, conflict):
        self.s3, self.bucket, self.conflict = s3, bucket, conflict

    def get(self, key):
        try:
            got = self.s3.get_object(Bucket=self.bucket, Key=key)
        except self.s3.exceptions.NoSuchKey:
            return None
        return got["Body"].read(), got["LastModified"].timestamp(), got["ETag"], got.get("Metadata", {})

    def put(self, key, data, metadata, if_match):
        cond = {"IfMatch": if_match} if if_match else {"IfNoneMatch": "*"}
        try:
            self.s3.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType="application/json",
                               ContentEncoding="gzip", **cond)
        except self.s3.exceptions.ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("PreconditionFailed", "ConditionalRequestConflict"):
                raise self.conflict() from exc
            raise


def seal_builds(stage: str, store=None, sealed: dict | None = None) -> list[str]:
    """Record in the data bucket's build registry that each snapshot version was read from the real game
    files (sealed, source "files"), with the Steam build id build_watch recorded for it. When the
    registry pairs a version with other build ids, the files' id is added and a warning line is printed
    (and returned); the deploy goes on. Never fails the deploy."""
    try:
        sealed = sealed_builds() if sealed is None else sealed
        if not sealed:
            print("Builds: no sealed build ids to record.")
            return []
        mod = _build_registry_module()
        if store is None:
            import boto3
            store = _RegistryStore(boto3.client("s3", config=retry_config()), DATA_BUCKETS[stage], mod.Conflict)
        warnings = mod.seal(store, sealed, conflict=mod.Conflict)
        for line in warnings:
            print("Builds: " + line, flush=True)
        print(f"Builds: sealed {', '.join(sorted(sealed))} in the registry.")
        return warnings
    except Exception as exc:  # noqa: BLE001 -- the registry is bookkeeping; a deploy must not die of it
        print(f"Builds: WARNING the build registry was not updated ({type(exc).__name__}).", flush=True)
        return []


# The "reason" of a rebuild marker that mark_unfinished wrote and no rebuild has replaced yet.
UNFINISHED = "unfinished rebuild"


def read_rebuild_marker(s3, bucket: str) -> tuple[dict | None, str | None]:
    """The stage's rebuild marker and its ETag. (None, None) when there is none; the value alone is None
    when it can't be parsed. Any other failure to read raises."""
    from botocore.exceptions import ClientError

    try:
        marker = s3.get_object(Bucket=bucket, Key=PROFILE_REBUILD_KEY)
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in ("NoSuchKey", "404"):
            raise
        return None, None
    try:
        value = json.loads(marker["Body"].read())
    except ValueError:
        value = None  # Rebuild and replace an unreadable marker.
    return value, marker["ETag"]


def write_rebuild_marker(s3, bucket: str, value: dict, etag: str | None) -> str | None:
    """Replace the marker read with `etag` (None: create it). Returns the new ETag."""
    condition = {"IfMatch": etag} if etag else {"IfNoneMatch": "*"}
    return s3.put_object(Bucket=bucket, Key=PROFILE_REBUILD_KEY, Body=json.dumps(value).encode(),
                         ContentType="application/json", **condition).get("ETag")


# Accepts a deploy onto a stage whose last rebuild did not finish (ship.py and release.py pass it on).
ALLOW_UNFINISHED = "--allow-unfinished-rebuild"


# A newer parser alone records that a patch is owed instead of rebuilding, unless this flag and a reason are given.
ALLOW_REBUILD = "--allow-rebuild"


def patch_only(marker, inputs: dict) -> bool:
    """A clean (or patch_owed) marker, a newer parser (not below an owed one), and the same log reading,
    stats layout and known IDs: what tools/patch_runs.py can bring up to date without a rebuild."""
    if not isinstance(marker, dict) or marker.get("rolled_back") or marker.get("reason") == UNFINISHED:
        return False
    live, new = marker.get("parser_version"), inputs.get("parser_version")
    return (type(live) is int and type(new) is int and new > live
            and new >= marker.get("patch_owed", {}).get("parser_version", new)   # lower than owed is an undo
            and marker.get("known_ids_sha256") == inputs.get("known_ids_sha256")   # held runs need a rebuild
            and all(marker.get(k) == inputs.get(k) for k in ("derivation", "stats_layout")))


def rebuild_reason(argv: list) -> str:
    """The reason given with --allow-rebuild, or "" without the flag."""
    if ALLOW_REBUILD not in argv:
        return ""
    i = argv.index(ALLOW_REBUILD)
    value = argv[i + 1].strip() if i + 1 < len(argv) else ""
    return "no reason given" if not value or value.startswith("--") else value


def log_allowed_rebuild(stage: str, reason: str) -> None:
    log = LOCAL / "local_data" / "deploy-logs" / "rebuild-ok.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    when = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    with open(log, "a", encoding="utf-8") as f:
        f.write(f"{when} {stage} {(CURRENT_COMMIT or 'unknown')[:7]} {reason}\n")
    print(f"Runs: rebuild of {stage} allowed: {reason}", flush=True)


def settle_patch_owed(marker, inputs: dict):
    """The marker a rebuild starts from when a patch is owed: without the owed record. For other code than the
    owed one (the old code included) every profile is rebuilt, and every log when the owed code read them
    differently, as uploads made meanwhile carry its numbers."""
    if not isinstance(marker, dict) or "patch_owed" not in marker:
        return marker
    base = {k: v for k, v in marker.items() if k != "patch_owed"}
    owed = marker["patch_owed"]
    if owed != inputs:
        base["rolled_back"] = True
        if owed.get("derivation") != inputs.get("derivation"):
            base["derivation"] = 0
    return base


def unfinished_notice(stage: str, marker: dict) -> str:
    what = ("a full rebuild of every profile" if marker.get("rolled_back")
            else "the unfinished part of that rebuild")
    return f"{stage}'s last rebuild did not finish (marker: {UNFINISHED}), so this deploy would run {what}."


def mark_unfinished(stage: str, inputs: dict | None = None, allow_unfinished: bool = False,
                    allow_rebuild: str = "") -> tuple[dict | None, str | None]:
    """Before a forward deploy switches anything: when `inputs` differ from the stage's rebuild marker, write
    a marker saying what is owed until a rebuild finishes, so that a release taken back after a rebuild that
    stopped half way (or before it ran) is rebuilt. Uploads already carry the new numbers once the code is
    live. What is owed:
    parser or known IDs changed (or no readable marker, or a full rebuild already owed): "rolled_back";
    log reading changed: derivation 0; only the stats layout changed: the previous marker with a stats
    layout no commit has. Returns the marker as it was, the ETag now stored and the value now stored, for
    rebuild_held_runs.
    A marker that can't be read or written refuses the deploy, and so does one already marked unfinished
    unless `allow_unfinished`.
    When only the parser is newer (patch_only) and `allow_rebuild` is empty, the marker gets
    {"patch_owed": inputs} instead, so rebuild_held_runs skips the rebuild and recount."""
    import boto3
    from botocore.exceptions import BotoCoreError, ClientError

    bucket = DATA_BUCKETS[stage]
    if inputs is None:
        inputs = profile_rebuild_inputs()
    try:
        with TIMINGS.step("unfinished marker"):
            s3 = boto3.client("s3", config=retry_config())
            previous, etag = read_rebuild_marker(s3, bucket)
            if previous == inputs:
                return previous, etag, previous
            old = previous if isinstance(previous, dict) else {}
            if old.get("reason") == UNFINISHED and not allow_unfinished:
                raise DeployError(f"deploy refused, nothing was switched: {unfinished_notice(stage, old)} "
                                  f"Pass {ALLOW_UNFINISHED} to accept it.")
            if not allow_rebuild and patch_only(previous, inputs):
                mark = {**old, "patch_owed": inputs}
                if mark != previous:
                    etag = write_rebuild_marker(s3, bucket, mark, etag)
                return previous, etag, mark
            if allow_rebuild:
                log_allowed_rebuild(stage, allow_rebuild)
            previous = settle_patch_owed(previous, inputs)
            old = previous if isinstance(previous, dict) else {}
            changed = [key for key in inputs if old.get(key) != inputs[key]]
            flagged = dict(inputs)
            if not old or old.get("rolled_back") or {"parser_version", "known_ids_sha256"} & set(changed):
                flagged["rolled_back"] = True
            if "derivation" in changed:
                flagged["derivation"] = 0
            elif "rolled_back" not in flagged:
                flagged = {**old, "stats_layout": "unfinished"}
            mark = {**flagged, "reason": UNFINISHED}
            etag = write_rebuild_marker(s3, bucket, mark, etag)
    except (BotoCoreError, ClientError, OSError) as exc:
        raise DeployError(f"deploy refused, nothing was switched: {stage}'s rebuild marker could not be "
                          f"read or written ({exc}).") from exc
    return previous, etag, mark


def rebuild_held_runs(stage: str, inputs: dict | None = None, marked: tuple | None = None) -> None:
    """Refresh profiles and stats only for inputs the stage has yet to rebuild. `inputs` is what
    validate_site returned; None works them out here. A marker left by a rollback (mark_rollback) rebuilds
    every profile: the profiles uploaded to meanwhile still carry the newer parser's stamp, so --scoped
    would pass them over. A --rollback deploy does not come here (recount_after_rollback).
    `marked` is what mark_unfinished returned; None reads the marker here. The clean marker is written only
    after every pass succeeded; once the profile and log passes have, the mark is narrowed to the stats recount.
    A marker another writer changed meanwhile is left alone and fails the deploy, as does any other failure here."""
    import boto3
    from botocore.exceptions import BotoCoreError, ClientError

    # The exceptions a rebuild can fail with; the timings call these "warned", and each fails the deploy.
    carried = (BotoCoreError, ClientError, DeployError, OSError, ValueError)
    bucket = DATA_BUCKETS[stage]
    python = _venv_bin() / ("python.exe" if os.name == "nt" else "python")
    # Whether the log-reading (privacy) backfill is pending: None until the marker says so. A stage
    # is only certified when this function can prove a pending backfill completed.
    backfill_pending = None
    backfill_done = False
    unfinished = False  # an earlier deploy left its rebuild unfinished
    try:
        with TIMINGS.step("rebuild gate", warn_on=carried) as gate:
            if inputs is None:
                inputs = profile_rebuild_inputs()
            s3 = boto3.client("s3", config=retry_config())
            if marked is None:
                previous, etag = read_rebuild_marker(s3, bucket)
                mark = previous
            else:
                previous, etag, mark = marked   # mark: the value the stored marker should still hold
            owed_here = isinstance(mark, dict) and mark.get("patch_owed") == inputs
            unfinished = isinstance(previous, dict) and previous.get("reason") == UNFINISHED
            labels = {"parser_version": "parser version", "stats_layout": "stats layout",
                      "derivation": "log reading", "known_ids_sha256": "known IDs"}
            changed_keys = [key for key in inputs if not isinstance(previous, dict) or previous.get(key) != inputs[key]]
            changed = ", ".join(labels[key] for key in changed_keys)
            backfill_pending = "derivation" in changed_keys
            rolled_back = isinstance(previous, dict) and bool(previous.get("rolled_back"))
            if rolled_back:
                changed = ", ".join(filter(None, (UNFINISHED if unfinished else "first deploy after a rollback", changed)))
            gate.note("patch owed" if owed_here else
                      "rebuild needed: " + changed if previous != inputs else "inputs match the last rebuild")
        if owed_here:
            print(f"Runs: PATCH OWED on {stage}: newer parser, rebuild and recount skipped "
                  "(tools/patch_runs.py stamp records it done).")
            TIMINGS.skipped("rebuild_profiles", "patch owed")
            TIMINGS.skipped("rebuild_stats", "patch owed")
            return
        if previous == inputs:
            print(f"Runs: {stage} parser version, log reading and known IDs match the last successful rebuild. Skipping.")
            TIMINGS.skipped("rebuild_profiles", "inputs unchanged")
            TIMINGS.skipped("rebuild_stats", "inputs unchanged")
            return
        print(f"Runs: rebuilding {stage} profiles and stats ({changed})...", flush=True)
        # a stats layout change alone needs no profile pass: the recount below reads every month file itself
        profiles_owed = rolled_back or changed_keys not in (["derivation"], ["stats_layout"])
        if profiles_owed:
            with TIMINGS.step("rebuild_profiles", warn_on=carried):
                # --scoped rebuilds only the profiles the change can affect (tools/rebuild_scope.py) and
                # prints one decision line; with no earlier marker there is nothing to scope against.
                mode = "--scoped" if isinstance(previous, dict) and not rolled_back else "--all"
                run([str(python), str(SRC / "tools" / "rebuild_profiles.py"), mode, "--strict", "--bucket", bucket],
                    env=rebuild_env(), stream=True)
        else:
            TIMINGS.skipped("rebuild_profiles", "log reading changed only" if backfill_pending else "stats recount only")
        if "derivation" in changed_keys:
            # A change to the log reading needs no re-parse (a raw reparse could also write over a
            # month an upload is writing): every run with a stored log, those without a raw copy
            # too, gets its numbers and records read again, and a run the corrected reading finds
            # nothing for loses what an older reading wrote. A run that could not be read, or a
            # month that kept losing to uploads, fails the step, so the marker below is not moved.
            # Not carried on past like the other rebuilds: until this pass has read every stored
            # log, public numbers may still hold what an older reading published (a privacy
            # fix), so a failure here fails the deploy: nothing is stamped Gamma OK, the marker
            # stays, and the next deploy runs the pass again.
            try:
                with TIMINGS.step("rebuild_measured", warn_on=carried):
                    # What the pass replaces is saved in the main checkout, not the export that is thrown
                    # away. A retry reuses the folder, and the bytes saved first stay.
                    backup = f"{stage}-derivation{inputs['derivation']}-{(CURRENT_COMMIT or 'unknown')[:7]}"
                    print(f"Runs: replaced files are saved in local_data/rebuild-backups/{backup}", flush=True)
                    run([str(python), str(SRC / "tools" / "rebuild_profiles.py"), "--measured", "--all", "--backup-dir",
                         str(main_checkout() / "local_data" / "rebuild-backups" / backup), "--bucket", bucket],
                        env=rebuild_env(), stream=True)
            except carried as exc:
                raise BackfillFailed(f"{stage} log-reading backfill did not complete ({exc}); "
                                  "the deploy is not certified. Fix it and deploy again.") from exc
            backfill_done = True
        if backfill_pending and not backfill_done:  # guard: a pending backfill that never ran
            raise BackfillFailed(f"{stage} log-reading backfill was required but did not run; "
                                 "the deploy is not certified. Fix it and deploy again.")
        if profiles_owed or backfill_done:
            # only the recount is left: a failure there must not cost the passes above again
            owed = {**inputs, "stats_layout": "unfinished", "reason": UNFINISHED}
            try:
                etag, mark = write_rebuild_marker(s3, bucket, owed, etag), owed
            except (BotoCoreError, ClientError, OSError) as exc:
                print(f"Warning: {stage}'s rebuild marker was not narrowed to the stats recount ({exc}).",
                      file=sys.stderr)
        with TIMINGS.step("rebuild_stats", warn_on=carried):
            run([str(python), str(SRC / "tools" / "rebuild_stats.py"), "--bucket", bucket], env=rebuild_env(),
                stream=True)
        try:
            write_rebuild_marker(s3, bucket, inputs, etag)
        except ClientError as exc:
            if exc.response["Error"]["Code"] not in ("PreconditionFailed", "ConditionalRequestConflict"):
                raise
            stored, stored_etag = read_rebuild_marker(s3, bucket)
            if stored != inputs:
                if stored != mark:
                    raise BackfillFailed(f"{stage} rebuild marker was changed by another writer during the rebuild; "
                                         "it is left as it is and the deploy is not certified. "
                                         "Deploy again.") from exc
                write_rebuild_marker(s3, bucket, inputs, stored_etag)
    except BackfillFailed:
        raise
    except carried as exc:
        if unfinished:
            raise BackfillFailed(f"{stage} unfinished rebuild did not complete ({exc}); "
                                 "the deploy is not certified. Fix it and deploy again.") from exc
        if backfill_pending is not False and not backfill_done:
            # Could not read the marker, or the raw reparse failed ahead of the log pass: the
            # backfill is pending or unknowable, so nothing is certified.
            raise BackfillFailed(f"{stage} log-reading backfill could not be shown to complete ({exc}); "
                                 "the deploy is not certified. Fix it and deploy again.") from exc
        raise BackfillFailed(f"{stage} profile rebuild did not complete ({exc}); the rebuild marker is left "
                             "unfinished and the deploy is not certified. Fix it and deploy again.") from exc
    if stage == "prod":  # a rebuild ran: every skip returned above
        after_data_change.start()


def tip_has_versions(stage: str, inputs: dict) -> bool:
    """Whether the stage's branch tip on origin has the PARSER_VERSION and DERIVATION_VERSION of `inputs`.
    False when the tip or a version can't be read."""
    try:
        tip = remote_tip(next(b for b, st in DEPLOY_BRANCHES.items() if st == stage))
        for path, name, key in (("run.py", "PARSER_VERSION", "parser_version"),
                                ("infra/lambda/ingest/handler.py", "DERIVATION_VERSION", "derivation")):
            found = version_in(git("show", f"{tip}:{path}"), name) if tip else None
            if not found or int(found[1]) != inputs[key]:
                return False
    except (DeployError, OSError):
        return False
    return True


def mark_rollback(stage: str, inputs: dict) -> bool:
    """Before a --rollback deploy switches anything: flag the stage's rebuild marker, so the next forward
    deploy rebuilds every profile. When the marker's log reading is not the one of `inputs` it stores 0, so
    the next forward deploy re-reads every log, whichever reading it ships. Returns False, writing nothing, when the
    marker already equals `inputs` and the branch tip has the same versions (a rollback that changes nothing
    the rebuild reads). The marker alone does not show that: a release that failed half way has switched the
    code, and ship.py pushes before it deploys, so the tip covers it. A marker that can't be read or written
    refuses the rollback."""
    import boto3
    from botocore.exceptions import BotoCoreError, ClientError

    bucket = DATA_BUCKETS[stage]
    try:
        with TIMINGS.step("rollback marker"):
            s3 = boto3.client("s3", config=retry_config())
            try:
                marker = s3.get_object(Bucket=bucket, Key=PROFILE_REBUILD_KEY)
            except ClientError as exc:
                if exc.response["Error"]["Code"] not in ("NoSuchKey", "404"):
                    raise
                marker = None
            previous = None
            if marker:
                try:
                    previous = json.loads(marker["Body"].read())
                except ValueError:
                    pass  # replaced below
            owed = previous.get("patch_owed") if isinstance(previous, dict) else None
            if inputs in (previous, owed) and tip_has_versions(stage, inputs):
                return False   # owed: stored runs stay as they are, so no recount with a patch outstanding
            old = previous.get("derivation") if isinstance(previous, dict) else None
            flagged = {**inputs, "derivation": old if type(old) is int and old == inputs["derivation"] else 0,
                       "rolled_back": True}
            if isinstance(previous, dict) and previous.get("reason") == UNFINISHED:
                flagged["reason"] = UNFINISHED   # stored runs are still half rebuilt
            condition = {"IfMatch": marker["ETag"]} if marker else {"IfNoneMatch": "*"}
            s3.put_object(Bucket=bucket, Key=PROFILE_REBUILD_KEY, Body=json.dumps(flagged).encode(),
                          ContentType="application/json", **condition)
    except (BotoCoreError, ClientError, OSError) as exc:
        raise DeployError(f"rollback refused, nothing was switched: {stage}'s rebuild marker could not be "
                          f"read or written ({exc}).") from exc
    return True


def recount_after_rollback(stage: str, flagged: bool) -> None:
    """After a --rollback deploy: recount the stats when mark_rollback flagged the marker. Stored runs are
    never rebuilt (a rollback puts back code, and an older reading would overwrite published numbers without
    the backup newer versions make), and the marker is left alone. A failed recount only warns: it must not
    block an urgent undo, and the flag makes the next forward deploy recount."""
    from botocore.exceptions import BotoCoreError, ClientError

    TIMINGS.skipped("rebuild_profiles", "rollback: code only")
    if not flagged:
        TIMINGS.skipped("rebuild_stats", "inputs unchanged")
        return
    print("Runs: this rollback put back code only; stored runs were not rebuilt. See "
          'docs/development.md, "Taking a release back without the owner".', flush=True)
    carried = (BotoCoreError, ClientError, DeployError, OSError, ValueError)
    python = _venv_bin() / ("python.exe" if os.name == "nt" else "python")
    print(f"Runs: recounting {stage} stats...", flush=True)
    try:
        with TIMINGS.step("rebuild_stats", warn_on=carried):
            run([str(python), str(SRC / "tools" / "rebuild_stats.py"), "--bucket", DATA_BUCKETS[stage]],
                env=rebuild_env(), stream=True)
        if stage == "prod":
            after_data_change.start()
    except carried as exc:
        print(f"Warning: {stage} stats recount did not complete ({exc}). The next forward deploy recounts.",
              file=sys.stderr)


def build_stamp(stage: str, commit: str | None, now: datetime.datetime | None = None) -> dict:
    """What build.json records. `commit` is the exported commit (dirty false). None means the working tree is
    deployed as it is: the stamp names HEAD, and dirty is true only if tracked files have uncommitted changes."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    dirty = commit is None and bool(git("status", "--porcelain", "--untracked-files=no"))
    return {"commit": commit or git("rev-parse", "HEAD"),
            "deployed": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "stage": stage, "dirty": dirty}


def write_build_stamp(dist: Path, stage: str, commit: str | None) -> dict:
    stamp = build_stamp(stage, commit)
    (dist / BUILD_STAMP_NAME).write_text(json.dumps(stamp), encoding="utf-8")
    return stamp


def _pending_invalidation_file(stage: str) -> Path:
    return _git_common() / f"slay-my-stats-{stage}-pending-invalidation"


def read_pending_invalidation(f: Path) -> list[str]:
    """The keys uploaded (or about to be) that no invalidation has covered yet. A record that can't be
    understood means everything ("*")."""
    try:
        keys = json.loads(f.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except ValueError:
        return ["*"]
    return keys if isinstance(keys, list) and all(isinstance(k, str) for k in keys) else ["*"]


def note_pending_invalidation(f: Path, keys: list[str]) -> None:
    """Add `keys` to the record, replacing the file whole so a crash can't leave half of one."""
    merged = list(dict.fromkeys([*read_pending_invalidation(f), *keys]))
    tmp = f.with_name(f.name + ".new")
    with tmp.open("w", encoding="utf-8") as out:
        json.dump(merged, out)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, f)


def upload_order(key: str) -> tuple[int, str]:
    """Files pages point to, then the other pages and the manifest, then index.html, then build.json."""
    if key == BUILD_STAMP_NAME:
        return 3, key
    if key == "index.html":
        return 2, key
    return (1 if key.endswith(".html") or key == "asset-manifest.json" else 0), key


def upload_changed_dist(pending: Path | None = None) -> list[str]:
    """
    Upload only the dist/ files whose content differs from S3. `aws s3 sync`
    can't tell: build_site.py rewrites every file, so all of them always look
    newer. Compares MD5 against the S3 ETag, which is the MD5 for any object
    uploaded in one part (dist files are far below the CLI's 8 MB multipart
    threshold). Uploads in upload_order. With `pending` (prod), the keys that keep their name are recorded
    there before anything is sent. Returns the uploaded keys.
    """
    listing = run([
        "aws", "s3api", "list-objects-v2", "--bucket", SITE_BUCKET, "--delimiter", "/", "--output", "json",
        "--query", "Contents[].[Key, ETag]",
    ], capture=True).stdout
    remote = {key: etag.strip('"') for key, etag in (json.loads(listing) or [])}

    dist = SRC / "dist"
    files = {f.relative_to(dist).as_posix(): f for f in dist.rglob("*") if f.is_file()}
    changed = [key for key in sorted(files, key=upload_order)
               if remote.get(key) != hashlib.md5(files[key].read_bytes()).hexdigest()]
    if pending:
        note_pending_invalidation(pending, [key for key in changed if not _HASHED_KEY.search(key)])
    for key in changed:
        run(["aws", "s3", "cp", str(files[key]), f"s3://{SITE_BUCKET}/{key}", "--no-progress",
             "--content-type", CONTENT_TYPES[files[key].suffix],
             "--cache-control", dist_cache_control(key)])
    return changed


def check_top_level() -> None:
    """Fail closed unless the top-level game data (card_data.json, art, ...) in LOCAL equals the newest
    stable game-data snapshot, file for file (tools/game_builds.py manifest_problems)."""
    sys.path.insert(0, str(SRC / "tools"))
    import importlib
    game_builds = importlib.import_module("game_builds")
    # Two roots: LOCAL holds the ignored game data; the policy is a tracked file of the commit (SRC).
    found = game_builds.manifest_problems(Path(LOCAL), game_builds.load_policy(Path(SRC) / "tools" / "game_builds_policy.json"))
    if found:
        raise DeployError("the top-level game data is not the newest stable snapshot:" + chr(10) + "  " + (chr(10) + "  ").join(found))


def check_game_builds() -> None:
    """Stop unless every ingested build has its game data and every art file a snapshot names is stored
    (tools/game_builds.py, run from the main checkout that holds game_art/ and game_builds/)."""
    sys.path.insert(0, str(SRC / "tools"))
    import importlib
    game_builds = importlib.import_module("game_builds")
    # Two roots, never mixed: `root=LOCAL` is the ignored data (game_builds/, game_art/, top-level data,
    # run_db); `tracked=SRC` is the commit's own files (card_versions*.json, policy, patch notes). The main
    # checkout may sit on another branch and lack the tracked ones.
    found = game_builds.problems(
        game_builds.ingested_builds(Path(LOCAL) / "local_data" / "run_db" / "runs.duckdb"), Path(LOCAL),
        game_builds.load_policy(Path(SRC) / "tools" / "game_builds_policy.json"), tracked=Path(SRC),
        notes=game_builds.change_notes(Path(LOCAL) / "local_data" / "run_db" / "runs.duckdb"),
        news=importlib.import_module("build_card_versions").load_news(
            Path(SRC) / "tools" / "patch_notes_card_changes.json"))
    if found:
        raise DeployError("game data per build is incomplete:\n  " + "\n  ".join(found))
    print("Site: every ingested build has its game data.", flush=True)


def check_art() -> None:
    """Stop unless the art on disk (LOCAL) is exactly what the deployed commit's
    tools/art_manifest.json lists, so a stale or partial bake can't become the catalog."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("art_manifest", Path(__file__).with_name("art_manifest.py"))
    art_manifest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(art_manifest)
    timings: dict = {}
    try:
        art_manifest.require_match(LOCAL, SRC / "tools" / "art_manifest.json", "the deploy", timings)
    except SystemExit as e:
        raise DeployError(str(e))
    finally:
        if timings:
            print(f"Site: art check timings: root={Path(LOCAL).resolve()} files={timings['files']} "
                  f"bytes={timings['bytes']} walk={timings['walk']:.2f}s "
                  f"read+hash={timings['read_hash']:.2f}s compare={timings.get('compare', 0.0):.2f}s",
                  flush=True)
    print("Site: art matches tools/art_manifest.json.", flush=True)


def art_source(folder: str) -> Path:
    """Use the exported commit for tracked art and the main checkout for baked inputs."""
    return SRC if folder in COMMITTED_ART_DIRS else LOCAL


def art_digests() -> dict[str, str]:
    digests = {}
    for folder in ART_DIRS:
        source = art_source(folder)
        root = source / folder
        if not root.is_dir():
            if folder == "game_art":   # none until the first snapshot (tools/game_builds.py)
                continue
            raise DeployError(f"Missing art folder: {root}")
        for path in sorted(root.rglob("*")):
            if path.is_file():
                digests[path.relative_to(source).as_posix()] = hashlib.md5(path.read_bytes()).hexdigest()
    return digests


def save_art_manifest(s3, bucket: str, digests: dict, etag: str | None) -> str:
    condition = {"IfMatch": etag} if etag else {"IfNoneMatch": "*"}
    return s3.put_object(Bucket=bucket, Key=ART_MANIFEST_KEY, Body=json.dumps(digests).encode(),
                         ContentType="application/json", **condition)["ETag"]


def read_art_manifest(s3, bucket: str, digests: dict) -> tuple[dict, str]:
    from botocore.exceptions import ClientError

    try:
        obj = s3.get_object(Bucket=bucket, Key=ART_MANIFEST_KEY)
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in ("NoSuchKey", "404"):
            raise
    else:
        with obj["Body"] as body:
            return json.load(body), obj["ETag"]

    # Seed from existing content so the first deploy only sends objects whose bytes differ.
    # Record the baseline before uploading so a failed invalidation can be retried on the next deploy.
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=SITE_BUCKET)
    remote = {obj["Key"]: obj["ETag"].strip('"') for page in pages for obj in page.get("Contents", [])
              if obj["Key"] in digests}
    return remote, save_art_manifest(s3, bucket, remote, None)


def upload_art_object(s3, key: str, digest: str) -> None:
    path = art_source(key.partition("/")[0]) / key
    content_type = CONTENT_TYPES.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    with path.open("rb") as body:
        s3.put_object(Bucket=SITE_BUCKET, Key=key, Body=body, CacheControl=ART_CACHE_CONTROL,
                      ContentType=content_type, ContentMD5=base64.b64encode(bytes.fromhex(digest)).decode())


def reheader(stage: str) -> None:
    """
    Set the Cache-Control values above on everything already in the bucket,
    then invalidate it (prod; gamma's CloudFront caches nothing).

    A normal deploy only sends files whose content
    changed, so anything uploaded before these headers existed -- and any art
    folder the game didn't change this round -- would keep serving no
    Cache-Control forever. This rewrites each object's metadata in place (an
    S3-to-S3 copy, so no bytes leave this machine).

    Replacing metadata replaces all of it, Content-Type included, and for a
    copy within S3 the CLI doesn't guess one from the extension the way an
    upload does: left alone, every file comes back as binary/octet-stream and
    the browser downloads index.html instead of showing it. So the type is
    passed explicitly, from CONTENT_TYPES.

    The invalidation is the point, not an afterthought: CloudFront stores a
    response's headers alongside its body, so every edge keeps handing out the
    old header-less response until its own copy expires.

    Run by hand after changing any of the *_CACHE_CONTROL values:
        python tools/deploy.py --reheader
    """
    # The same top-level keys upload_changed_dist() compares against.
    listing = run([
        "aws", "s3api", "list-objects-v2", "--bucket", SITE_BUCKET, "--delimiter", "/", "--output", "json",
        "--query", "Contents[].Key",
    ], capture=True).stdout
    keys = json.loads(listing) or []
    unknown = [key for key in keys if Path(key).suffix not in CONTENT_TYPES]
    if unknown:
        raise DeployError(f"no Content-Type known for {', '.join(unknown)} -- add it to CONTENT_TYPES")
    for key in keys:
        run(["aws", "s3", "cp", f"s3://{SITE_BUCKET}/{key}", f"s3://{SITE_BUCKET}/{key}",
             "--no-progress", "--metadata-directive", "REPLACE",
             "--content-type", CONTENT_TYPES[Path(key).suffix],
             "--cache-control", dist_cache_control(key)])
    for d in ART_DIRS:
        # One pass per image type, since a folder can hold both.
        for ext in ART_EXTENSIONS:
            print(f"Site: re-heading {d}/*{ext}...", flush=True)
            run(["aws", "s3", "cp", f"s3://{SITE_BUCKET}/{d}/", f"s3://{SITE_BUCKET}/{d}/",
                 "--recursive", "--no-progress", "--exclude", "*", "--include", f"*{ext}",
                 "--metadata-directive", "REPLACE",
                 "--content-type", CONTENT_TYPES[ext],
                 "--cache-control", ART_CACHE_CONTROL], stream=True)
    if stage == "prod":
        invalidate(["/*"])


def invalidate(paths: list[str]) -> None:
    """Drop these paths from every CloudFront edge. Each counts against the 1,000 free a month."""
    dist_id = run([
        "aws", "cloudfront", "list-distributions", "--output", "text",
        "--query", f"DistributionList.Items[?contains(Aliases.Items, '{DOMAIN_NAME}')].Id",
    ], capture=True).stdout.strip()
    if not dist_id:
        raise DeployError(f"no CloudFront distribution found for {DOMAIN_NAME}")
    run(["aws", "cloudfront", "create-invalidation", "--distribution-id", dist_id,
         "--paths", *paths, "--output", "text", "--query", "Invalidation.Id"])


def ingest_function_url() -> str:
    """The ingest Lambda's Function URL, from the deployed stack's outputs."""
    url = run([
        "aws", "cloudformation", "describe-stacks", "--stack-name", STACK_NAME, "--output", "text",
        "--query", "Stacks[0].Outputs[?OutputKey=='IngestFunctionUrl'].OutputValue",
    ], capture=True).stdout.strip()
    if not url.startswith("https://"):
        raise DeployError("stack has no IngestFunctionUrl output")
    return url


def smoke_test_ingest(url: str) -> None:
    """
    POST an empty body to the ingest Function URL. The function rejects it (404: nothing is
    served at its root), and that is the pass: it started and answered. A 5xx is Lambda reporting that the
    code failed to load or crashed (a bad import answers 502 to every upload), and no answer at
    all is as bad, so either fails the deploy.
    """
    print(f"Check: ingest function answers ({url})...", flush=True)
    req = urllib.request.Request(url, data=b"{}", method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            status = resp.status
    except urllib.error.HTTPError as e:
        status = e.code
    except OSError as e:
        raise DeployError(f"ingest function did not answer: {e}")
    if status >= 500:
        raise DeployError(f"ingest function answered {status} to an empty request -- it is failing "
                          "(likely at import); every upload from the mod would get this. "
                          f"See the {STACK_NAME} Ingest log group in CloudWatch.")
    print(f"Check: ingest function answered {status}, so it starts.")


def _gamma_ok_file() -> Path:
    return _git_common() / "slay-my-stats-gamma-ok"


def _stage_ok_file(stage: str) -> Path:
    return _gamma_ok_file().with_name(f"slay-my-stats-{stage}-ok")


def _ui_diff_base_file() -> Path:
    return _gamma_ok_file().with_name("slay-my-stats-gamma-ui-base")


def record_stage_ok(stage: str, commit: str | None) -> None:
    """Remember the commit `stage` just deployed, after its last step passed. A dirty tree isn't a commit, so it
    records nothing. For gamma, the browser checks pick their files from a second stamp (popup_files_changed),
    which a rollback leaves where it was: it ran no browser checks."""
    if not commit:
        return
    if stage == "gamma":
        base = _ui_diff_base_file()
        if "--rollback" not in sys.argv:
            base.write_text(commit, encoding="utf-8")
        elif not base.exists():   # keep the pass from before this rollback; empty means unknown, so all run
            f = _gamma_ok_file()
            base.write_text(f.read_text(encoding="utf-8") if f.exists() else "", encoding="utf-8")
    _stage_ok_file(stage).write_text(commit, encoding="utf-8")


def record_gamma_ok(commit: str | None) -> None:
    record_stage_ok("gamma", commit)


def clear_stage_ok(stage: str) -> None:
    """A live deploy of `stage` is starting: its old pass must not cover a half-finished deploy."""
    f = _stage_ok_file(stage)
    if stage == "gamma" and f.exists() and not _ui_diff_base_file().exists():
        _ui_diff_base_file().write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    f.unlink(missing_ok=True)


def require_gamma_ok(commit: str | None) -> None:
    """Production only takes a commit gamma has already deployed and passed. DEPLOY_SKIP_GAMMA=1 overrides."""
    if os.environ.get("DEPLOY_SKIP_GAMMA") == "1":
        print("Check: skipping the gamma gate (DEPLOY_SKIP_GAMMA=1).")
        return
    head = commit or git("rev-parse", "HEAD")
    f = _gamma_ok_file()
    ok = f.read_text(encoding="utf-8").strip() if f.exists() else ""
    if ok != head:
        raise DeployError(f"gamma hasn't deployed and passed this commit ({head[:7]}"
                          + (f"; it last passed {ok[:7]}" if ok else "; it has no pass recorded") + "). "
                          "Push it to gamma first: DEPLOY_YES=1 git push origin main:gamma. "
                          "For a hotfix, DEPLOY_SKIP_GAMMA=1.")


def _validated_file() -> Path:
    return _git_common() / "slay-my-stats-validated"


def record_validated(stage: str, commit: str | None) -> None:
    """Remember that the push validated `commit` for `stage` (one `<stage> <sha>` line per stage), which is what
    lets the deploy after the push skip the browser checks. Validation writes nothing live."""
    if not commit:
        return
    f = _validated_file()
    lines = f.read_text(encoding="utf-8").splitlines() if f.exists() else []
    lines = [x for x in lines if x.split(" ")[0] != stage] + [f"{stage} {commit}"]
    f.write_text("\n".join(lines) + "\n", encoding="utf-8")


def is_validated(stage: str, commit: str | None) -> bool:
    f = _validated_file()
    return bool(commit) and f.exists() and f"{stage} {commit}" in f.read_text(encoding="utf-8").splitlines()


def remote_tip(branch: str) -> str:
    """What origin's `branch` points at right now (git ls-remote), not the local remote-tracking ref."""
    r = subprocess.run(["git", "ls-remote", "origin", f"refs/heads/{branch}"], cwd=_HERE, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode:
        raise DeployError(f"could not read origin/{branch} (git ls-remote): {(r.stderr or r.stdout).strip()}")
    return r.stdout.split("\t")[0].strip() if r.stdout.strip() else ""


# The browser checks of a gamma deploy, which files each covers and how they run side by side are in
# tools/ui_checks.py. POPUP_SIZES is the two desktop windows check_popups opens (the by-hand run covers more).
POPUP_SIZES = ui_checks.POPUP_SIZES


def popup_files_changed(commit: str | None, files: tuple[str, ...] = ()) -> list[str] | None:
    """The files (all of them, or those matching the `files` pathspecs) that differ between the commit gamma
    last passed (rollbacks aside) and this one, a rename counting under both names; None when that can't be told."""
    f = _ui_diff_base_file()
    if not f.exists():
        f = _gamma_ok_file()
    ok = f.read_text(encoding="utf-8").strip() if f.exists() else ""
    if not commit or not ok:
        return None
    diff = subprocess.run(["git", "diff", "--name-only", "--no-renames", ok, commit, "--", *files], cwd=_HERE,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return None if diff.returncode else [line for line in diff.stdout.splitlines() if line]


# ---- skipping the browser checks when the change cannot reach the built site ----

# Paths whose change cannot alter dist/ (checked against build_site.py, run.py, tools/game_builds.py and
# tools/power_curve, which never read docs/, a .md file or infra/): the Lambda code, the CDK stack and
# infra tests, docs, Markdown anywhere, and tools/test_*.py (and tools/browser_checks/test_*.py). Everything else (run.py, build_site.py, js/,
# site/, css, other tools/*.py, JSON data) can, so a change to it runs the checks.
UI_SKIP_PREFIXES = ("infra/", "docs/")


def ui_skippable_path(path: str) -> bool:
    d, _, name = path.rpartition("/")
    return (path.startswith(UI_SKIP_PREFIXES) or path.endswith(".md")
            or (d in ("tools", "tools/browser_checks") and name.startswith("test_") and name.endswith(".py")))


def _ui_baseline_file() -> Path:
    return _git_common() / "slay-my-stats-ui-baseline"


def read_ui_baseline(stage: str) -> tuple[str, str] | None:
    """(commit, borrowed-inputs fingerprint) of the stage's last full UI-check pass, or None."""
    f = _ui_baseline_file()
    if not f.exists():
        return None
    for line in f.read_text(encoding="utf-8").splitlines():
        parts = line.split(" ")
        if len(parts) == 3 and parts[0] == stage:
            return parts[1], parts[2]
    return None


def record_ui_baseline(stage: str, commit: str, fingerprint: str) -> None:
    """Remember that the full UI-check suite passed on `commit` with these borrowed inputs (one line per
    stage). Only a clean pass of the selected checks calls this, never a skip or a failure."""
    f = _ui_baseline_file()
    lines = f.read_text(encoding="utf-8").splitlines() if f.exists() else []
    lines = [x for x in lines if x.split(" ")[0] != stage] + [f"{stage} {commit} {fingerprint}"]
    f.write_text("\n".join(lines) + "\n", encoding="utf-8")


# Ignored entries of the main checkout that are borrowed but that neither the build nor a browser check reads
# (notes, editor and agent state, logs). Left out of the fingerprint, or any note edit would rerun every check.
FINGERPRINT_IGNORES = (".claude", ".pytest_cache", "debug.log", "*.md", "*.code-workspace")


def _input_digest(path: Path) -> str:
    """sha256 of a borrowed file. fight_demand.json loses its "fetched" block first: every deploy refreshes
    the file, and that block only says when."""
    data = path.read_bytes()
    if path.name == "fight_demand.json":
        try:
            doc = json.loads(data)
            doc.pop("fetched", None)
            data = json.dumps(doc, sort_keys=True).encode()
        except (ValueError, AttributeError, TypeError):
            pass   # not the expected shape: its raw bytes stand
    return hashlib.sha256(data).hexdigest()


def _walk(folder: Path):
    """(folder, sorted file names) of every folder under `folder`, in a fixed order. Raises instead of leaving
    anything out: on a folder that can't be listed, and on a directory symlink, which os.walk does not follow."""
    def stop(error):
        raise error

    for root, dirs, files in os.walk(folder, onerror=stop):
        dirs.sort()
        for d in dirs:
            if os.path.islink(os.path.join(root, d)):
                raise OSError(f"{os.path.join(root, d)} is a directory link, so its files would be left out")
        yield root, sorted(files)


def borrowed_fingerprint(local: Path | None = None, manifest: Path | None = None) -> str | None:
    """A fingerprint of the ignored inputs an export borrows from the main checkout (_borrowed_candidates):
    files by content, art folders by tools/art_manifest.json (check_art has just proved the art matches
    it, so the manifest's bytes stand for the art), other folders (game_builds, game_art ...) by every
    file's path, size and modified time. None when it can't be told."""
    local = Path(local or LOCAL)
    manifest = Path(manifest or SRC / "tools" / "art_manifest.json")
    try:
        art_dirs, art_hash = set(), ""
        if manifest.is_file():
            spec = importlib.util.spec_from_file_location("art_manifest", Path(__file__).with_name("art_manifest.py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            art_dirs, art_hash = set(mod.ART_DIRS), hashlib.sha256(manifest.read_bytes()).hexdigest()
        h = hashlib.sha256()
        for name in sorted(set(_borrowed_candidates(local))):
            p = local / name
            if not p.exists() or any(fnmatch.fnmatch(name, pat) for pat in FINGERPRINT_IGNORES):
                continue
            if p.is_file():
                h.update(f"file {name} {_input_digest(p)}\n".encode())
            elif name in art_dirs:
                h.update(f"art {name} {art_hash}\n".encode())
            else:
                h.update(f"dir {name}\n".encode())
                for root, files in _walk(p):
                    for fn in files:
                        fp = Path(root) / fn
                        s = fp.stat()
                        h.update(f"{fp.relative_to(p).as_posix()} {s.st_size} {s.st_mtime_ns}\n".encode())
        return h.hexdigest()
    except Exception as e:  # any doubt runs the checks
        print(f"Check: could not fingerprint the borrowed inputs ({e}).")
        return None


def _git_out(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=repo, stdin=subprocess.DEVNULL, capture_output=True)


def ui_skip_decision(stage: str, commit: str | None, fingerprint: str | None, repo: Path | None = None) -> tuple[bool, str]:
    """(skip, message): skip the browser checks only when the stage has a recorded clean pass on an ancestor
    of `commit`, the diff since it lists only ui_skippable_path paths (deletions and moves count under their
    old and new names; a type change always runs) and the borrowed inputs are unchanged. Any doubt or
    error runs them. The message is the line to print: why they skip, or why they run."""
    repo = Path(repo or _HERE)
    try:
        if not commit:
            return False, "no commit (a working tree is deployed as it is)"
        if not fingerprint:
            return False, "the borrowed inputs could not be fingerprinted"
        base = read_ui_baseline(stage)
        if not base:
            return False, f"no UI-check pass recorded for {stage}"
        base_sha, base_fp = base
        shas = []
        for ref in (base_sha, commit):
            r = _git_out(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
            if r.returncode:
                return False, f"{ref[:7]} is not a commit here"
            shas.append(r.stdout.decode().strip())
        if _git_out(repo, "merge-base", "--is-ancestor", shas[0], shas[1]).returncode != 0:
            return False, f"the recorded pass {base_sha[:7]} is not an ancestor of {commit[:7]}"
        d = _git_out(repo, "diff", "--name-status", "-z", "--no-renames", shas[0], shas[1])
        if d.returncode:
            return False, "the diff since the recorded pass could not be read"
        tokens = d.stdout.decode("utf-8", errors="replace").split("\0")
        if tokens and tokens[-1] == "":
            tokens.pop()
        if len(tokens) % 2:
            return False, "the diff since the recorded pass could not be parsed"
        changes = list(zip(tokens[::2], tokens[1::2]))
        for status, path in changes:
            if status not in ("A", "M", "D"):
                return False, f"{path} changed type or status ({status})"
            if not ui_skippable_path(path):
                return False, f"{path} changed ({status}), and it can change the site"
        if fingerprint != base_fp:
            return False, "the borrowed inputs (art, game data) changed since the recorded pass"
        return True, (f"ui checks skipped: only Lambda/doc/test files changed since {base_sha[:7]} "
                      f"({len(changes)} files); borrowed inputs unchanged")
    except Exception as e:
        return False, f"could not decide ({e})"


# ---- reusing a browser job that already passed on identical content (release.py export-check, then the deploy) ----

UI_PROOF_MAX = 500   # passes kept, oldest dropped (a full run is a few dozen jobs)
UI_PROOF_MAX_AGE_S = 7 * 24 * 3600   # an older pass is not reused
_PROOF_PARTS = (("files", "the files this check depends on"), ("borrowed", "the borrowed inputs (art, game data)"),
                ("users", "the local profiles"), ("env", "Python or Playwright"))


def _proof_file() -> Path:
    found = git("rev-parse", "--git-common-dir", cwd=LOCAL)
    if not found:
        raise OSError(f"no git directory for {LOCAL}")
    common = Path(found)
    return (common if common.is_absolute() else Path(LOCAL) / common).resolve() / "slay-my-stats-ui-proof.json"


def _folder_digest(folder: Path) -> str:
    """Every file of `folder` by path and content."""
    h = hashlib.sha256()
    for root, files in _walk(folder):
        for fn in files:
            fp = Path(root) / fn
            h.update(f"{fp.relative_to(folder).as_posix()} {hashlib.sha256(fp.read_bytes()).hexdigest()}\n".encode())
    return h.hexdigest()


def _tree_files(tree: str) -> dict:
    """{path: "mode type blob"} of every committed file under `tree`, from one git call. Raises when unreadable."""
    r = _git_out(Path(LOCAL), "ls-tree", "-r", "-z", "--full-tree", tree)
    if r.returncode or not r.stdout:
        raise OSError(f"git ls-tree {tree[:7]} failed")
    entries = r.stdout.decode("utf-8", errors="surrogateescape").split("\0")
    return {path: what for what, _, path in (e.partition("\t") for e in entries if e)}


_LOADED: dict = {}   # the .py entries of a tree -> ui_closure.closure of them


def _loaded_scripts(files: dict) -> dict:
    """The .py files of `files` that building or checking the site can load (tools/ui_closure.py), read from
    their committed blobs. Raises when that can't be told."""
    scripts = {p: v for p, v in files.items() if p.endswith(".py")}
    key = frozenset(scripts.items())
    if key not in _LOADED:
        _LOADED[key] = ui_closure.closure(ui_closure.read_blobs(Path(LOCAL), scripts))
    return _LOADED[key]


def _job_files(job, files: dict) -> dict:
    """The entries of `files` that can change what `job` finds. A .py file counts when it can be loaded at all,
    wherever it lives; another file unless ui_skippable_path. Either way ui_checks.affects may place it elsewhere."""
    loaded = _loaded_scripts(files)
    return {p: v for p, v in files.items()
            if (p in loaded if p.endswith(".py") else not ui_skippable_path(p)) and ui_checks.affects(job, p)}


def _job_digest(job, files: dict) -> str:
    h = hashlib.sha256()
    for path, what in sorted(_job_files(job, files).items()):
        h.update(f"{what}\t{path}\0".encode("utf-8", errors="surrogateescape"))
    return h.hexdigest()


def _changed_names(job, old_tree, files: dict) -> str:
    """" (up to 3 files of `job` that differ from `old_tree`)", or "" when that can't be told."""
    try:
        was, now = _job_files(job, _tree_files(old_tree)), _job_files(job, files)
        names = sorted(p for p in was.keys() | now.keys() if was.get(p) != now.get(p))
    except Exception:   # only the wording depends on it
        return ""
    more = f" +{len(names) - 3} more" if len(names) > 3 else ""
    return f" ({', '.join(names[:3])}{more})" if names else ""


def ui_inputs_key(commit: str | None) -> tuple[dict | None, str]:
    """(the files a browser job's pass depends on, "") or (None, why it can't be told). Taken BEFORE the
    export is made and handed to check_ui, which takes it again: an input that changed in between, or while
    the checks ran, would otherwise be recorded as checked. The committed tree (cut down per job when a pass
    is recorded or looked up: _job_digest) and the local profiles count by content. Borrowed files do too, but borrowed folders (art included, since export-check does not run
    check_art and so can't trust art_manifest.json) count by each file's path, size and modified time."""
    try:
        if not commit:
            return None, "no commit"
        borrowed = borrowed_fingerprint(LOCAL, manifest=Path(LOCAL) / "no-art-manifest")
        if not borrowed:
            return None, "the borrowed inputs could not be fingerprinted"
        tree = git("rev-parse", "--verify", f"{commit}^{{tree}}", cwd=LOCAL)
        if not tree:
            return None, f"{commit[:7]} is not a commit here"
        return {"tree": tree, "borrowed": borrowed,
                "users": _folder_digest(Path(LOCAL) / "local_data" / "users")}, ""
    except Exception as e:   # any doubt runs the checks
        return None, f"could not tell what the checks depend on ({type(e).__name__}: {e})"


def ui_proof_key(commit: str | None, inputs: tuple[dict | None, str] | None) -> tuple[dict | None, str, bool]:
    """(the key to reuse and record passes under, "", False) or (None, why there is none, whether the inputs
    differ from `inputs`, ui_inputs_key as taken before the export). Only an export holds exactly the
    commit's files, so a checkout (SRC with a .git) gets no key."""
    before, why_not = inputs or (None, "no key was taken before the export")
    if not before:
        return None, why_not, False
    if ui_inputs_key(commit)[0] != before:
        return None, "the inputs changed since the export was made", True
    if (Path(SRC) / ".git").exists():
        return None, "the checks run on a checkout, not on an export of the commit", False
    try:
        env = f"{sys.version} playwright {importlib.metadata.version('playwright')}"
    except Exception as e:
        return None, f"could not tell the Playwright version ({type(e).__name__}: {e})", False
    return {**before, "env": env}, "", False


def _job_id(job) -> list:
    return [job.check.name, job.check.script, *job.argv]


def read_ui_proofs() -> list:
    """The recorded passes, oldest first. Raises when the store is there but can't be read."""
    f = _proof_file()
    if not f.exists():
        return []
    passes = json.loads(f.read_text(encoding="utf-8"))["passes"]
    if not isinstance(passes, list) or not all(isinstance(x, dict) for x in passes):
        raise ValueError("not a list of passes")
    return passes


def reusable_jobs(jobs, key: dict) -> tuple[list, list, str]:
    """(jobs that passed on this very key, jobs to run, why those run). The key's tree counts, per job, only as
    the files that can change what it finds."""
    try:
        passes = read_ui_proofs()
    except Exception as e:
        return [], list(jobs), f"the record of passes is unreadable ({type(e).__name__}: {e})"
    try:
        files = _tree_files(key["tree"])
        _loaded_scripts(files)
    except Exception as e:
        return [], list(jobs), f"could not tell which committed files count ({type(e).__name__}: {e})"
    reused, todo, reasons = [], [], []
    oldest = time.time() - UI_PROOF_MAX_AGE_S
    for job in jobs:
        same = [x for x in passes if x.get("job") == _job_id(job)]
        fresh = [x for x in same if isinstance(x.get("recorded_at"), (int, float)) and x["recorded_at"] >= oldest]
        want = _proof_of(job, key, files)
        if any(all(x.get(k) == want[k] for k, _ in _PROOF_PARTS) for x in fresh):
            reused.append(job)
            continue
        todo.append(job)
        differs = []
        for k, words in (_PROOF_PARTS if same else ()):
            if same[-1].get(k) != want[k]:
                differs.append(words + (_changed_names(job, same[-1].get("tree"), files) if k == "files" else ""))
        reason = (f"{', '.join(differs)} differ from its last pass" if differs
                  else f"its last pass is older than {UI_PROOF_MAX_AGE_S // 86400} days" if same
                  else "no pass recorded for it")
        reasons.append(f"{job.label}: {reason}")
    return reused, todo, "; ".join(reasons)


def _proof_of(job, key: dict, files: dict) -> dict:
    """What a pass of `job` on `key` is matched by: its own files' digest in place of the whole tree."""
    return {**{k: v for k, v in key.items() if k != "tree"}, "files": _job_digest(job, files)}


def record_ui_proofs(jobs, key: dict) -> None:
    """Add `jobs` as passed on `key`. Written whole and atomically; a write that loses to another session, or
    fails, only means those jobs run again."""
    if not jobs:
        return
    tmp = None
    try:
        try:
            passes = read_ui_proofs()
        except (ValueError, KeyError, TypeError):
            passes = []   # a damaged store is replaced
        files = _tree_files(key["tree"])
        new = [{"job": _job_id(j), **_proof_of(j, key, files)} for j in jobs]
        passes = [x for x in passes if {k: v for k, v in x.items() if k not in ("recorded_at", "tree")} not in new]
        now = time.time()
        # "tree" is not matched on: it only lets a later run name the files that differ.
        passes += [{**x, "tree": key["tree"], "recorded_at": now} for x in new]
        f = _proof_file()
        fd, tmp = tempfile.mkstemp(dir=f.parent, prefix=f.name + ".", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump({"passes": passes[-UI_PROOF_MAX:]}, out)
        os.replace(tmp, f)
    except Exception as e:
        print(f"Check: could not record the UI passes ({type(e).__name__}: {e}).")
        if tmp:
            Path(tmp).unlink(missing_ok=True)


def check_ui(stage: str, commit: str | None, st: Step | None = None,
             inputs: tuple[dict | None, str] | None = None) -> bool:
    """
    Gamma only, after the build and before the upload: run the browser checks (tools/ui_checks.py) the files
    changed since gamma's last pass can reach, side by side, on the built site, and stop on any failure
    (a cut-off pop-up, sideways scroll, a page that jumps, a bare 4-digit count, a script error ...). A file
    no list names runs every check, and says so. A check that can't run (no local profiles, no Playwright, a
    browser that won't start, a timeout) is noted and doesn't stop the deploy. DEPLOY_SKIP_POPUPS=1,
    DEPLOY_SKIP_PARTNERS=1 and DEPLOY_SKIP_OVERFLOW=1 skip their groups.
    A job that already passed on the same committed files it depends on, borrowed inputs, local profiles and Python and
    Playwright versions (ui_proof_key; release.py export-check records them) is not run again, for up to
    UI_PROOF_MAX_AGE_S. `inputs` is ui_inputs_key(commit) from before the export; without it nothing is reused
    or recorded, and if it no longer holds, nothing is recorded and the result is False.
    Returns True only when the selected jobs all passed, now or on that identical content, with no group
    skipped by DEPLOY_SKIP_* and no check left unrun; a step with no selected job returns False.
    With --rollback (tools/ship.py passes it for a rollback) nothing runs: the check table is this
    checkout's, and the older commit's scripts may not fit it.
    """
    st = st or Step({})
    if stage != "gamma":
        st.skip("gamma only")
        return False
    if "--rollback" in sys.argv:
        print("Check: browser checks are not run on a rollback.")
        st.skip("rollback")
        return False
    skipped_groups = tuple(g for g, var in ui_checks.SKIP_VARS.items() if os.environ.get(f"DEPLOY_SKIP_{var}") == "1")
    for g in skipped_groups:
        print(f"Check: skipping the {g} checks (DEPLOY_SKIP_{ui_checks.SKIP_VARS[g]}=1).")
    sel = ui_checks.select(popup_files_changed(commit))
    todo = ui_checks.order_for_report(ui_checks.plan_jobs(sel, skipped_groups=skipped_groups))
    print("Check: " + ui_checks.describe(sel, skipped_groups=skipped_groups).replace("\n", "\nCheck: "), flush=True)
    if todo:
        print("Check: " + ui_checks.describe_jobs(todo), flush=True)
    if not todo:
        st.skip("nothing to run: " + (", ".join(skipped_groups) + " skipped" if skipped_groups else "no covered file changed"))
        return False
    users = LOCAL / "local_data" / "users"
    if not (users / "_index.json.gz").exists():
        print(f"Check: no local profiles in {users}, skipping the UI checks.")
        st.skip("no local profiles")
        return False
    key, why_not, changed = ui_proof_key(commit, inputs)
    if key:
        reused, todo, why_not = reusable_jobs(todo, key)
        if reused:
            print(f"Check: reused {len(reused)} UI job pass(es) recorded on identical content: "
                  + ", ".join(j.label for j in reused))
    if why_not:
        print(f"Check: not reused: {why_not}.")
    if not todo:
        st.skip("every selected job already passed on identical content")
        return not skipped_groups
    print(f"Check: running {len(todo)} UI job(s) in a local browser, {ui_checks.default_cap()} slots...", flush=True)
    results = ui_checks.run_checks(todo, env={**os.environ, "SMS_LOCAL_USERS": str(users)}, cwd=SRC, python=sys.executable)
    for r in results:   # one row per job, so a slow check shows in the timings record, not only in the console
        TIMINGS.add(f"ui check {r.job.label or r.check.name}", getattr(r, "seconds", 0.0), within="ui checks",
                    status={"ok": "ok", "FAILED": "failed"}.get(r.status, "warned"), note=r.status)
    failed, unrun = ui_checks.report(results)
    if not changed and inputs and inputs[0]:
        changed = ui_inputs_key(commit)[0] != inputs[0]
    if changed:
        print("Check: the inputs changed after the export or while the checks ran, "
              "so no pass is recorded and the UI baseline stays.")
    elif key and not skipped_groups:
        record_ui_proofs([r.job for r in results if r.status == "ok"], key)
    if unrun:
        st.warn("could not run: " + ", ".join(unrun))
        print("Note: could not run (no verdict): " + ", ".join(unrun))
    if failed:
        raise DeployError(f"UI check failed: {', '.join(failed)} (lines above). "
                          "Fix it, or DEPLOY_SKIP_OVERFLOW=1 / DEPLOY_SKIP_POPUPS=1 / DEPLOY_SKIP_PARTNERS=1 to deploy anyway.")
    # The selection covers every file changed since gamma's last pass, so a clean pass of it moves the chain.
    return not unrun and not skipped_groups and not changed


def _feedback_ok_file() -> Path:
    return _gamma_ok_file().with_name("slay-my-stats-feedback-ok")


def deploy_feedback_table() -> None:
    """Deploy the feedback table's stack: its diff, then a y/N (only DEPLOY_YES=feedback skips it,
    since the table holds every note). Records the commit when the file is committed as deployed."""
    env = _cdk_env()
    print("Feedback table: comparing its stack with AWS (cdk diff)...", flush=True)
    output = run(["cdk", "diff", FEEDBACK_STACK], cwd=SRC / "infra", env=env, stream=True).stdout
    if "There were no differences" in output:
        print("Feedback table: no changes.")
    else:
        if os.environ.get("DEPLOY_YES") == "feedback":
            print("Feedback table: deploying these changes (DEPLOY_YES=feedback).")
        elif not ask("Deploy these feedback table changes?", "owner step, not for agents: DEPLOY_YES=feedback python tools/deploy.py --feedback-table"):
            raise DeployError("feedback table deploy declined")
        try:
            run(["cdk", "deploy", FEEDBACK_STACK, "--exclusively", "--require-approval", "never"], cwd=SRC / "infra", env=env)
        finally:
            note_deploy_finished()
    if git("status", "--porcelain", "--", FEEDBACK_STACK_FILE):
        print(f"Note: {FEEDBACK_STACK_FILE} has uncommitted changes, so no deploy is recorded; "
              "commit it and run --feedback-table again.")
        return
    _feedback_ok_file().write_text(git("rev-parse", "HEAD"), encoding="utf-8")
    print("Feedback table: deployed; recorded.")


def deploy_edge_alarms() -> None:
    """Deploy the CloudFront alarms' stack: its diff, then a y/N (DEPLOY_YES=edge skips it). Nothing
    gates a push on it: the alarms watch the site, the site never calls them."""
    env = _cdk_env()
    print("Edge alarms: comparing their stack with AWS (cdk diff)...", flush=True)
    output = run(["cdk", "diff", EDGE_ALARMS_STACK], cwd=SRC / "infra", env=env, stream=True).stdout
    if "There were no differences" in output:
        print("Edge alarms: no changes.")
        return
    if os.environ.get("DEPLOY_YES") == "edge":
        print("Edge alarms: deploying these changes (DEPLOY_YES=edge).")
    elif not ask("Deploy these edge alarm changes?", "owner step, not for agents: DEPLOY_YES=edge python tools/deploy.py --edge-alarms"):
        raise DeployError("edge alarms deploy declined")
    try:
        run(["cdk", "deploy", EDGE_ALARMS_STACK, "--exclusively", "--require-approval", "never"], cwd=SRC / "infra", env=env)
    finally:
        note_deploy_finished()
    print("Edge alarms: deployed. A first deploy emails a subscription link; confirm it.")


def require_feedback_table(commit: str | None) -> None:
    """Stop a deploy while the feedback stack's file (in `commit`, or the working tree) differs from its last --feedback-table deploy."""
    f = _feedback_ok_file()
    done = f.read_text(encoding="utf-8").strip() if f.exists() else ""
    if not done:
        raise DeployError("the feedback table has no deploy recorded. "
                          "Run tools/deploy.py --feedback-table first.")
    if git("diff", "--name-only", done, *([commit] if commit else []), "--", FEEDBACK_STACK_FILE):
        raise DeployError(f"{FEEDBACK_STACK_FILE} changed since the feedback table was last deployed "
                          f"({done[:7]}). Run tools/deploy.py --feedback-table first.")


# What the ingest test gate watches: run.py (the parser and its help text), the Lambda code and the tests.
# A push that changes none of these (a site-only nit) skips the gate.
TEST_FILES = ("run.py", "relic_rolls.py", "shop_prices_seed.py", "shop_balance.py", "relic_prices.json", "card_shop.json", "infra/lambda", "infra/tests", "tools/power_curve/derive_telemetry.py",
              "tools/power_curve/fight_hp.py", "tools/power_curve/concoct_checked.json",
              "tools/power_curve/kept.py", "tools/deploy.py")   # this file holds the gate's module list and allowed skips
# Each module runs in its own process: test_measured patches measured.measured at import, which must not
# reach test_ingest. test_measured holds DerivationVersionGuard (pins what the stored-log reading publishes);
# test_log_health holds the cut-off-log rule and the logHealth sanitizer.
TEST_MODULES = ("infra.tests.test_ingest", "infra.tests.test_measured", "infra.tests.test_log_health", "infra.tests.test_growth")
TEST_MODULE = TEST_MODULES[0]  # the run that must show the help-invariants scan
# Tests the gate lets skip, by test name, each with the reason. A skipped test did not check anything, so
# any other skip fails the deploy. The local-runs help scan must never be listed here.
_NO_LOCAL_LOGS = ("resolves its inputs from its own checkout's ignored event-log folders, which the deploy "
                  "export does not carry (reason: no logged runs with their runs here)")
ALLOWED_SKIPS: dict[str, str] = {
    "test_snapshot_matches_helplog_cs": "reads the mod repo's HelpLog.cs, which the deploy export does not have; "
                                        "tools/helplog_fields.json is checked against run.py by tests that always run",
    "test_a_stored_run_gets_numbers_from_its_stored_log": _NO_LOCAL_LOGS,
    "test_an_upload_carries_them_on_the_run": _NO_LOCAL_LOGS,
    "test_card_table_matches_the_report": _NO_LOCAL_LOGS,
    "test_floors_match_export_measured": _NO_LOCAL_LOGS,
}


def parse_skips(output: str) -> list[str]:
    """Names of the tests a `unittest -v` run skipped. A test with a docstring prints its id line first and
    "<docstring> ... skipped" on the next line, so a skip line without an id takes the last id line's name."""
    skips, last = [], None
    for line in output.splitlines():
        m = re.match(r"(test\w+) \(\S+\)", line)
        if m:
            last = m[1]
        if re.search(r"\.\.\. skipped\b", line):
            skips.append(m[1] if m else (last or line.strip()))
        if re.search(r"\.\.\. (ok|FAIL|ERROR|skipped|expected failure|unexpected success)\b", line):
            last = None
    return skips


def _tests_ok_file() -> Path:
    return _git_common() / "slay-my-stats-tests-ok"


def test_files_changed(commit: str | None) -> list[str] | None:
    """The TEST_FILES that differ between the commit the tests last passed on and this one; None when that can't be told."""
    f = _tests_ok_file()
    ok = f.read_text(encoding="utf-8").strip() if f.exists() else ""
    if not commit or not ok:
        return None
    diff = subprocess.run(["git", "diff", "--name-only", ok, commit, "--", *TEST_FILES], cwd=_HERE,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return None if diff.returncode else [line for line in diff.stdout.splitlines() if line]


def top_level_values(path: Path) -> tuple[dict, Counter]:
    """(value node of each name assigned at `path`'s top level, how often each name is bound there), read
    without importing: what a deployed commit's own tools/deploy.py lists."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    values, bound = {}, Counter()
    for node in tree.body:
        targets = []
        if isinstance(node, ast.Assign):
            values.update({t.id: node.value for t in node.targets if isinstance(t, ast.Name)})
            targets = node.targets
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            values[node.target.id] = node.value
            targets = [node.target]
        elif isinstance(node, ast.AugAssign):
            targets = [node.target]
        bound.update(n.id for t in targets for n in ast.walk(t)
                     if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store))
    return values, bound


def gate_lists() -> tuple[tuple[str, ...], set[str]]:
    """(test modules, allowed skip names) as SRC's own tools/deploy.py lists them, read without importing it:
    an export of an older commit has its own tests, not necessarily this checkout's. The modules are its
    TEST_MODULES, or the single TEST_MODULE of an older file. A list that can't be read stops the deploy."""
    path = Path(SRC) / "tools" / "deploy.py"
    try:
        values, _ = top_level_values(path)
    except (OSError, SyntaxError, ValueError) as e:
        raise DeployError(f"Tests failed: cannot read the test list from {path}: {e}")

    def literal(node):
        try:
            return ast.literal_eval(node)
        except (ValueError, TypeError, SyntaxError):
            return None

    if "TEST_MODULES" in values:
        modules = literal(values["TEST_MODULES"])
    else:
        single = literal(values.get("TEST_MODULE"))
        modules = (single,) if isinstance(single, str) else None
    if not (isinstance(modules, tuple) and modules and all(isinstance(m, str) and m for m in modules)):
        raise DeployError(f"Tests failed: {path} has no readable, non-empty TEST_MODULES or TEST_MODULE.")
    skips = values.get("ALLOWED_SKIPS", ast.Dict(keys=[], values=[]))   # the reasons may be names, so keys only
    names = [literal(k) for k in skips.keys] if isinstance(skips, ast.Dict) else [None]
    if not all(isinstance(n, str) for n in names):
        raise DeployError(f"Tests failed: ALLOWED_SKIPS in {path} is not a dict with literal test names.")
    return modules, set(names)


def check_tests(commit: str | None, st: Step | None = None) -> None:
    """
    Before anything is deployed, when this deploy changes run.py, the Lambda or the tests (TEST_FILES, as
    seen from the commit the tests last passed on; unknown means run them): run the modules SRC's own
    tools/deploy.py lists (gate_lists; the first holds the run.py help checks and the local-runs scan),
    each in its own process, with the infra venv's python on the build. The tests-ok stamp is written only
    after all pass. Any failure, error or unloadable test (a missing boto3 included) stops the deploy.
    Unlike the browser checks it has no skip switch and "could not run" is a failure, not a note.
    The export has no local runs of its own, so the tests are pointed at the repo folder's (SMS_REPO_FOLDER).
    A skipped test fails the gate unless that file's ALLOWED_SKIPS names it, and the "help invariants:
    scanned N" line of the first module's run must show N > 0.
    """
    st = st or Step({})
    changed = test_files_changed(commit)
    if changed == []:
        print("Tests: no run.py, Lambda or test files changed since the tests last passed, skipping.")
        st.skip("no run.py, Lambda or test file changed")
        return
    python = _venv_bin() / ("python.exe" if os.name == "nt" else "python")
    modules, allowed = gate_lists()
    print("Tests: test suites (" + (", ".join(changed[:6]) + (" ..." if len(changed) > 6 else "")
          if changed else "changed files unknown") + ")...", flush=True)
    counts, nskips, scanned = [], 0, None
    for module in modules:
        try:
            result = run([str(python), "-m", "unittest", "-v", module], stream=True,
                         env={**os.environ, "SMS_REPO_FOLDER": str(LOCAL)})
        except DeployError as e:
            raise DeployError(f"Tests failed in {module}: {e} (output above). Fix them; there is no skip switch.")
        m = re.search(r"^Ran (\d+) tests? in", result.stdout, re.M)
        n = int(m[1]) if m else 0
        if n == 0:
            raise DeployError(f"Tests failed: {module} ran no tests.")
        skips = parse_skips(result.stdout)
        unlisted = [t for t in skips if t not in allowed]
        if unlisted:
            raise DeployError(f"Tests failed: skipped in {module}, so they checked nothing: " + ", ".join(unlisted)
                              + " (see the lines above; a skip needs a named reason in ALLOWED_SKIPS).")
        if module == modules[0]:
            scan = re.search(r"help invariants: scanned (\d+) local runs", result.stdout)
            if not scan or int(scan[1]) == 0:
                raise DeployError("Tests failed: the help-invariants scan saw no local runs "
                                  + ("(scanned 0)." if scan else "(its line is missing)."))
            scanned = scan[1]
        counts.append(n)
        nskips += len(skips)
    total = sum(counts)
    print(f"Tests: {total} passed ({' + '.join(map(str, counts))}), {nskips} skipped; "
          f"help invariants scanned {scanned} runs.", flush=True)
    st.note(f"{total} passed")
    if commit:
        _tests_ok_file().write_text(commit, encoding="utf-8")


# Read from the deployed commit's own copy of this file (bundle_files), so keep it a plain literal bound once.
INGEST_BUNDLE_FILES = (("card_versions.json", "CARD_VERSIONS"), ("tools/game_builds_policy.json", "BUILDS_POLICY"),
                       ("relic_prices.json", "RELIC_PRICES"), ("shop_prices_seed.py", "SHOP_PRICES_SEED"),
                       ("card_shop.json", "CARD_SHOP"),
                       ("shop_balance.py", "SHOP_BALANCE"))


def bundle_files() -> tuple[tuple[str, str], ...]:
    """INGEST_BUNDLE_FILES as SRC's own tools/deploy.py lists it: an older commit's bundle holds the files
    that commit reads, not the ones added since. A list that can't be read stops the deploy."""
    path = Path(SRC) / "tools" / "deploy.py"
    try:
        values, bound = top_level_values(path)
    except (OSError, SyntaxError, ValueError) as e:
        raise DeployError(f"the ingest bundle check cannot read {path}: {e}")
    if not bound["INGEST_BUNDLE_FILES"]:
        raise DeployError(f"{path} has no INGEST_BUNDLE_FILES: this commit predates the bundle check (added "
                          "2026-12-11), so this tool cannot tell whether its uploads would work.")
    if bound["INGEST_BUNDLE_FILES"] > 1:
        raise DeployError(f"INGEST_BUNDLE_FILES in {path} is bound more than once at top level.")
    try:
        files = ast.literal_eval(values["INGEST_BUNDLE_FILES"])
    except (KeyError, ValueError, TypeError, SyntaxError):
        raise DeployError(f"INGEST_BUNDLE_FILES in {path} is not a literal list.")
    if not (isinstance(files, tuple) and files and all(
            isinstance(f, tuple) and len(f) == 2 and all(isinstance(x, str) and x for x in f) for f in files)):
        raise DeployError(f"INGEST_BUNDLE_FILES in {path} is not a non-empty tuple of (file, constant) text pairs.")
    if any(len(set(column)) != len(files) for column in zip(*files)):
        raise DeployError(f"INGEST_BUNDLE_FILES in {path} lists a file or a constant twice.")
    return files


def check_ingest_bundle() -> None:
    """Stop unless the ingest Lambda's bundle will hold the files handler.since_rules() and run.py read from next to
    handler.py, as the deployed commit lists them (bundle_files): each source file exists at its exact (case-sensitive) tracked path and parses, and the
    bundler (`_CopyIngestSources`) copies it. A missing file in Lambda raises on every upload (2026-12-12)."""
    problems = []
    stack = (Path(SRC) / "infra" / "slay_my_stats" / "slay_my_stats_stack.py").read_text(encoding="utf-8")
    if "class _CopyIngestSources" not in stack:
        raise DeployError("the stack file has no class _CopyIngestSources, so the ingest bundle cannot be checked.")
    bundler = stack[stack.index("class _CopyIngestSources"):]
    bundler = bundler[:bundler.index("\nclass ") if "\nclass " in bundler[10:] else len(bundler)]
    files = bundle_files()
    for rel, const in files:
        path = Path(SRC) / rel
        names = {p.name for p in path.parent.iterdir()} if path.parent.is_dir() else set()
        if path.name not in names:
            problems.append(f"{rel} is not in the commit with exactly that name")
            continue
        try:
            text = path.read_text(encoding="utf-8")
            compile(text, rel, "exec") if rel.endswith(".py") else json.loads(text)
        except (ValueError, SyntaxError) as e:
            problems.append(f"{rel} does not parse: {e}")
        listed = re.search(rf"^INGEST_COPIED_\w+ = \([^)]*\b{const}\b", stack, re.M) and "for src in INGEST_COPIED_" in bundler
        if not (re.search(rf"shutil\.copy\(\s*{const}\b", bundler) or listed):
            problems.append(f"the ingest bundler does not copy {const} ({rel}) next to handler.py")
    if problems:
        raise DeployError("the ingest Lambda bundle is incomplete:" + chr(10) + "  " + (chr(10) + "  ").join(problems))
    names = [Path(rel).name for rel, _ in files]
    held = ", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else names[0]
    print(f"Site: the ingest bundle holds {held}.", flush=True)


def check_data_inputs() -> dict:
    """The input checks of the site validation that need no build: the art, the per-build game data, the
    ingest bundle and what the profile rebuild reads (returned, for rebuild_held_runs).
    One function, so the push validation and `--preflight` cannot drift apart."""
    check_art()
    check_game_builds()
    check_ingest_bundle()
    for folder in COMMITTED_ART_DIRS:
        if not (Path(SRC) / folder).is_dir():
            raise DeployError(f"Missing art folder: {Path(SRC) / folder}")
    return profile_rebuild_inputs()


def preflight(commit: str | None = None) -> None:
    """`--preflight`: export `commit` (default HEAD) and run the pre-push path's checks that need no build
    and no AWS (the export's top-level game-data check, the page check, and check_data_inputs: art, game
    data, ingest bundle, committed art folders, what the profile rebuild reads), writing nothing live and
    not building or deploying. Run it before a push to see a failure now."""
    global SRC
    commit = commit or git("rev-parse", "HEAD")
    with deploy_lock("preflight", commit):
        SRC = export = export_commit(commit)   # runs check_top_level() on the export
        try:
            check_site_pages()
            check_data_inputs()
        finally:
            finish_export(export)
            SRC = _HERE
    print(f"Preflight: {commit[:7]} passes the export, page, top-level, art, game-data and ingest-bundle checks.")


def validation_runs_site_lane(stage: str) -> bool:
    """Whether the pre-push validation runs the site lane (art check, site build). Prod skips it: gamma already
    validated the identical commit (require_gamma_ok enforces that) and the live phase rebuilds the site
    before uploading. The infra lane (`cdk diff`, which shows destroys against the prod stack) always runs."""
    return stage != "prod"


def validate_site(stage: str, commit: str | None = None, validated: bool = False,
                  inputs: tuple[dict | None, str] | None = None) -> dict:
    """The site steps that write nothing live: the art and data checks, the build into dist/ and the browser
    checks. `validated` (the push already passed them for this commit and stage) skips the browser checks.
    Returns what the profile rebuild reads (check_data_inputs)."""
    with TIMINGS.step("art check"):
        rebuild_inputs = check_data_inputs()
    print("Site: building dist/...", flush=True)
    with TIMINGS.step("site build"):
        run([sys.executable, str(SRC / "build_site.py")])
        dist = SRC / "dist"   # upload_changed_dist would only fail on these half way through
        unknown = sorted(f.relative_to(dist).as_posix() for f in dist.rglob("*")
                         if f.is_file() and f.suffix not in CONTENT_TYPES)
        if unknown:
            raise DeployError("dist/ holds files with no content type in CONTENT_TYPES: " + ", ".join(unknown))
        if not (dist / "index.html").is_file():
            raise DeployError("the build wrote no dist/index.html.")
    with TIMINGS.step("ui checks") as st:
        if validated:
            print("Check: the push already passed the UI checks for this commit, skipping them.")
            st.skip("validated by the push")
        elif stage != "gamma" or "--rollback" in sys.argv:
            check_ui(stage, commit, st, inputs)   # skips itself: gamma only, and not on a rollback
        else:
            fingerprint = borrowed_fingerprint()
            skip, why = ui_skip_decision(stage, commit, fingerprint)
            if skip:
                print(why)
                st.skip(why)
            else:
                print(f"ui checks run: {why}.")
                if check_ui(stage, commit, st, inputs) is True and commit and fingerprint:
                    record_ui_baseline(stage, commit, fingerprint)
    return rebuild_inputs


def deploy_site(stage: str, commit: str | None = None) -> None:
    """Upload art and the dist/ validate_site built, and invalidate: the site's live writes."""
    import boto3

    s3 = boto3.client("s3", config=retry_config())
    bucket = DATA_BUCKETS[stage]
    with TIMINGS.step("art discovery") as st:
        art = art_digests()
        deployed_art, art_etag = read_art_manifest(s3, bucket, art)
        changed_art = {key: digest for key, digest in art.items() if deployed_art.get(key) != digest}
        st.note(f"{len(changed_art)} of {len(art)} changed")
    if changed_art:
        print(f"Site: uploading {len(changed_art)} changed art files...", flush=True)
        with TIMINGS.step("art upload"), ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda item: upload_art_object(s3, *item), changed_art.items()))
    else:
        TIMINGS.skipped("art upload", "art unchanged")
        print(f"Site: art unchanged ({len(art)} files).", flush=True)

    write_build_stamp(SRC / "dist", stage, commit)
    print("Site: uploading changed dist/ files...", flush=True)
    with TIMINGS.step("dist upload") as st:
        pending = _pending_invalidation_file(stage) if stage == "prod" else None
        uploaded = upload_changed_dist(pending)
        st.note(f"{len(uploaded)} changed file(s)")
    changed = [*changed_art, *uploaded]
    # A content-hashed name was never requested before this upload, so no edge holds it.
    # Plus what an earlier deploy uploaded and never invalidated: its files now look unchanged.
    stale = list(dict.fromkeys([*(key for key in changed if not _HASHED_KEY.search(key)),
                                *(read_pending_invalidation(pending) if pending else [])]))
    if not stale:
        print("Site: nothing cached changed, skipping CloudFront invalidation.")
        TIMINGS.skipped("invalidation", "nothing cached changed")
    elif stage != "prod":
        print(f"Site: {stage}'s CloudFront caches nothing, so no invalidation.")
        TIMINGS.skipped("invalidation", "stage caches nothing")
    else:
        # Each listed path counts against the 1,000 free a month, so past a
        # handful one wildcard is cheaper. /u/* profile URLs are cached under
        # /index.html (the viewer-request rewrite runs before the cache lookup),
        # so invalidating /index.html covers them.
        with TIMINGS.step("invalidation"):
            invalidate(["/*"] if len(stale) > 10 or "*" in stale else ["/" + key for key in stale])
            pending.unlink(missing_ok=True)
    if changed_art:
        save_art_manifest(s3, bucket, {**deployed_art, **changed_art}, art_etag)


def smoke_test_site() -> None:
    """
    Load the deployed site the way a visitor's browser would (tools/smoke_site.py): pages answer,
    nothing that blocks rendering comes from another host, every script and stylesheet is served,
    the catalog and a player's data load. Retries while CloudFront finishes the invalidation.
    A failure here is a deployed site that is broken for visitors, so it fails the deploy.
    """
    print(f"Check: {DOMAIN_NAME} loads for a visitor...", flush=True)
    smoke_env = os.environ.copy()
    smoke_env.pop("SMS_SMOKE_COOKIE", None)
    if STACK_NAME == STAGES["gamma"][2]:
        # Use the same private configuration as CDK, never a credential in argv/logs.
        import hmac
        import hashlib
        import time
        config = json.loads((LOCAL / "infra" / "cdk.context.json").read_text())
        # The upload check's account, when set up, is not held to the per-address hourly limit.
        steam_id = config.get("gammaUploadCheckSteamId") or config["gammaAllowedSteamIds"][0]
        payload = steam_id + "." + str(int(time.time()) + 600)
        signature = hmac.new(config["gammaSessionSecret"].encode(), payload.encode(), hashlib.sha256).hexdigest()
        smoke_env["SMS_SMOKE_COOKIE"] = payload + "." + signature
        # Lets the upload check read the private analytics note it just caused (viewer address).
        smoke_env["SMS_SMOKE_BUCKET"] = DATA_BUCKETS["gamma"]
    r = subprocess.run([sys.executable, str(SRC / "tools" / "smoke_site.py"), DOMAIN_NAME],
                       env=smoke_env, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode:
        raise DeployError("the deployed site fails its visitor check:\n" + (r.stderr or r.stdout))
    print((r.stdout or "").strip())


PAGE_BROKEN, UNCHECKED = 4, 5   # tools/golive.py reads them
UPLOADS_BROKEN = 3


def upload_slot_refuses(url: str) -> None:
    """The website's upload route, asked without a sign-in: 401 means the function behind it ran."""
    req = urllib.request.Request(url, data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json", "Origin": f"https://{DOMAIN_NAME}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            status = resp.status
    except urllib.error.HTTPError as e:
        status = e.code
    except OSError as e:
        raise DeployError(f"{url} did not answer: {e}")
    if status != 401:
        raise DeployError(f"{url} answered {status} to a visitor with no sign-in, not 401")


def live_check(tries: int = 3, wait: float = 20.0) -> int:
    """After live: uploads (the mod's function and the website's slot route start), then pages. Exit 0,
    UPLOADS_BROKEN, or PAGE_BROKEN. A failure is asked again before it counts."""
    import time

    try:
        ingest = ingest_function_url()
    except Exception as e:  # noqa: BLE001 -- no AWS answer says nothing about the site
        print(f"Live check could not run: {e}", flush=True)
        return UNCHECKED

    def uploads():
        smoke_test_ingest(ingest)
        upload_slot_refuses(f"https://{DOMAIN_NAME}/auth/upload")

    for check, code in ((uploads, UPLOADS_BROKEN), (smoke_test_site, PAGE_BROKEN)):
        for attempt in range(1, tries + 1):
            try:
                check()
                break
            except Exception as e:  # noqa: BLE001
                print(f"Live check failed ({attempt}/{tries}): {e}", flush=True)
                if attempt == tries:
                    return code
                time.sleep(wait)
    print("Live check: the upload functions answer and pages load.")
    return 0


def check_site_pages() -> None:
    """Fail before cdk runs if a site/pages/ file name can't be a URL, or a What's new post
    (site/whats-new/) has a name or header the page can't use."""
    sys.path.insert(0, str(SRC))
    import build_site
    try:
        for name, f, _ in build_site.site_pages():
            build_site.page_body(name, f)
    except build_site.PageError as e:
        raise DeployError(str(e))


def refresh_cutoffs() -> None:
    """Pull the live rating cutoffs into the main checkout's fight_demand.json, which the build embeds as its
    fallback: a failed refresh is a warning while the old file is under 3 days old, an error otherwise."""
    import refresh_fight_demand
    try:
        refresh_fight_demand.refresh_or_keep(LOCAL / "fight_demand.json")
    except SystemExit as e:
        raise DeployError(str(e.code))


def main() -> int:
    global SRC, LOCAL, TIMINGS, CURRENT_COMMIT
    # The cdk diff echoed below has ✨ and └─; a cp1252 console can't print them.
    sys.stdout.reconfigure(errors="replace")
    if "--help" in sys.argv or "-h" in sys.argv:
        print(__doc__)   # before anything with a side effect: no checkout lookup, lock, network or git
        return 0
    TIMINGS = Timings()
    pre_push = "--pre-push" in sys.argv
    try:
        stage = use_stage(sys.argv)   # first: a refused --stage must not reach anything below
        if "--lock-status" in sys.argv or "--break-lock" in sys.argv:
            lock_status(break_it="--break-lock" in sys.argv)
            return 0
        LOCAL = main_checkout()
        if "--live-check" in sys.argv:
            return live_check()
        if "--preflight" in sys.argv:
            preflight(use_ref(sys.argv))
            return 0
        if "--feedback-table" in sys.argv:
            with deploy_lock("feedback table deploy", None):
                deploy_feedback_table()
            return 0
        if "--edge-alarms" in sys.argv:
            with deploy_lock("edge alarms deploy", None):
                deploy_edge_alarms()
            return 0
        if pre_push:
            pushed = check_pre_push(sys.stdin.read().splitlines())
            if pushed is None:
                return 0
            if os.environ.get("SHIP_ORCHESTRATED") != "1":
                from ship import SHIP_USAGE   # tools/ is on sys.path; ship.py has no import-time effects
                print("use: " + SHIP_USAGE, file=sys.stderr)
                return 1
            stage, commit = pushed
            set_stage(stage)
        else:
            commit = use_ref(sys.argv)
        if stage != "prod":
            print(f"Deploying to {stage}: {DOMAIN_NAME}")
        if "--reheader" in sys.argv:
            with deploy_lock(f"{stage} reheader", None):
                reheader(stage)
            print("Re-headed and invalidated. Browsers that already hold a copy "
                  "keep it until they next ask.")
            return 0
        export = None
        source = "commit export" if ("--ref" in sys.argv or pre_push) else "clean working tree"
        if commit is None:
            # No --ref: the working tree as it is. Clean, it is HEAD's commit.
            if git("status", "--porcelain", "--untracked-files=no"):
                print("Note: deploying a working tree with uncommitted changes.")
                source = "dirty working tree"
            else:
                commit = git("rev-parse", "HEAD")
        CURRENT_COMMIT = commit
        shipped = "--shipped" in sys.argv
        with deploy_lock(f"{stage} {'validate' if pre_push else 'deploy'}", commit):
            if shipped:
                branch = next(b for b, st in DEPLOY_BRANCHES.items() if st == stage)
                tip = remote_tip(branch)
                if tip != commit:
                    print(f"stale: {branch} is now {tip or 'missing'}; that push deploys it")
                    return 0
            timings_commit = commit or git("rev-parse", "HEAD")
            with TIMINGS.step("cutoffs refresh"):
                refresh_cutoffs()
            mark = FiveMinuteMark(TIMINGS)
            mark.start()
            try:
                inputs = None
                if "--ref" in sys.argv or pre_push:
                    if stage == "gamma":
                        inputs = ui_inputs_key(commit)   # before the export: see ui_inputs_key
                    with TIMINGS.step("export"):
                        SRC = export = export_commit(commit)
                with TIMINGS.step("page check"):
                    check_site_pages()
                if pre_push:
                    # Validation only: nothing live is written, so git can still reject the push
                    # without a stage ever serving a commit that did not land. Two lanes side by side:
                    # infra (tests, gates, cdk diff) and site (art check, build, browser checks). They share
                    # no written file: cdk reads the sources and writes only its own cdk.out and bundle
                    # folders, and the build writes only dist/, which cdk never reads.
                    # The gates are instant file and git reads: a refusal costs nothing, not a whole site lane.
                    require_feedback_table(commit)
                    if stage == "prod":
                        require_gamma_ok(commit)

                    def infra_lane():
                        with TIMINGS.step("ingest tests") as st:
                            check_tests(commit, st)
                        deploy_infra(apply=False)
                    lanes = {"infra": infra_lane}
                    if validation_runs_site_lane(stage):
                        lanes["site"] = lambda: validate_site(stage, commit, inputs=inputs)
                    else:
                        # Prod: gamma passed exactly this commit (require_gamma_ok above), and the live phase
                        # runs the art check and the build again before it uploads. The cdk diff stays.
                        TIMINGS.skipped("site lane", "gamma passed this commit")
                    run_lanes(lanes)
                    record_validated(stage, commit)
                else:
                    if "--rollback" not in sys.argv:   # putting an older commit back must not be refused
                        require_feedback_table(commit)
                    rebuild_inputs = validate_site(stage, commit, validated=shipped and is_validated(stage, commit),
                                                   inputs=inputs)
                    rollback = "--rollback" in sys.argv
                    # both write the rebuild marker before anything is switched
                    flagged = rollback and mark_rollback(stage, rebuild_inputs)
                    marked = None if rollback else mark_unfinished(
                        stage, rebuild_inputs, ALLOW_UNFINISHED in sys.argv,
                        rebuild_reason(sys.argv))
                    clear_stage_ok(stage)   # after the gates that write nothing: a refusal keeps the old pass
                    deploy_infra()
                    with TIMINGS.step("ingest smoke"):
                        smoke_test_ingest(ingest_function_url())
                    deploy_site(stage, commit)
                    with TIMINGS.step("site smoke"):
                        smoke_test_site()
                    seal_builds(stage)
                    if rollback:
                        recount_after_rollback(stage, flagged)
                    else:
                        rebuild_held_runs(stage, rebuild_inputs, marked)
                    if stage == "gamma":
                        record_gamma_ok(commit)
                    else:
                        record_stage_ok(stage, commit)
            finally:
                mark.stop()
                if not pre_push:
                    note_deploy_finished()
                # In finally, so a failed deploy still says where its time went.
                report_timings(TIMINGS, stage, timings_commit, "validation" if pre_push else source, LOCAL / TIMINGS_FILE)
                if export:
                    finish_export(export)
                    SRC = _HERE
    except DeployError as e:
        print(f"Deploy failed: {e}", file=sys.stderr)
        if pre_push:
            print("Push aborted. Push without validating or deploying with SKIP_DEPLOY=1 git push.", file=sys.stderr)
        return 1
    if pre_push:
        print(f"Validated {commit[:7]} for {stage}; git may take the push. ship.py deploys it after.")
        return 0
    print(f"Deployed{' ' + commit[:7] if commit else ''}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
