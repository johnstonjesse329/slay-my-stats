#!/usr/bin/env python
"""Intent checks: prove that what a branch MEANT to change on the site DID change.

Regression checks and Q&A can all pass while the thing a branch was agreed to add never shipped. Every UI
branch therefore commits a small spec, `intent-checks/<slug>.json` (slug = the branch name with each run of
characters outside [a-z0-9] replaced by `-`), naming the user-visible delta as selectors and expected values.
tools/release.py runs it locally and against the baseline build when the branch is marked ready, and again
against the same release on gamma and on prod. Format and examples: intent-checks/README.md.

    python tools/intent_check.py <spec.json>... --url http://127.0.0.1:8090 [--baseline] [--shots] [--player SLUG]

Rules the runner follows:
  - One browser per engine the checks use (Chromium, or a check's "engine": "webkit"), a fresh context per check.
    A missing engine is an error, never a pass. Per check: open the page, wait for `ready_when` to be visible (the
    positive loaded state; if it never shows, the check is INCONCLUSIVE, never a pass), run the steps, then
    the expectations. Each expectation auto-waits up to 5 s; a failed feature assertion is never retried.
  - One retry, for a stalled run-data download only (DataWatch): the page never reached `ready_when` and a
    same-origin /users/ .json(.gz) request was still pending after STALL_PENDING_S, failed at network level, or
    took over STALL_SLOW_S. The check is loaded once more in a fresh context; a second stall is inconclusive.
  - An expectation marked "new" must FAIL on the baseline build (origin/main) and pass everywhere else. With
    --baseline, a new expectation that passes, an old one that fails, or a ready_when/step that fails, is a
    failure with its own line (the last is inconclusive: the baseline could not show anything).
  - A {"scroll": [selector, pixels]} step sets the first match's scrollTop at once (no smooth scrolling) and fails
    if there is no match or it did not move. A {"swipe": selector} step (needs "touch": true) drags one finger 120 px up
    from the centre of the first match, and fails if there is no match or that point is off screen. A "topmost" expectation passes only when the first match is visible
    and every point sampled across its on-screen box hits it or a descendant (nothing is painted over it).
  - A "chart_updates" expectation counts Chart.js updates of one canvas with the check's own hook (ChartUpdates),
    read once the page is quiet. A count it cannot measure is a failure, and inconclusive on the baseline.
  - Screenshots go to output/intent/<release id or branch>/ on failure (--shots keeps the passes too).
  - Playwright missing is an error, never a silent skip.

Also here: validate_spec (a typo in a spec fails at `ready`), ui_files_changed (is a branch a UI change),
serve_local (serve a worktree's own build on a free port), gamma_cookie (a signed gamma session minted in
memory, never printed) and wait_for_sha (poll which commit a stage serves before asserting anything).

Exit codes: 0 pass, 1 fail or inconclusive, 2 usage error or invalid spec.
"""
from __future__ import annotations

import argparse
import contextlib
import gzip
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

GAMMA_HOST = "gamma.slay-my-stats.com"
STAGE_URLS = {"gamma": f"https://{GAMMA_HOST}", "prod": "https://slay-my-stats.com"}
COOKIE_NAME = "__Host-gamma"
DEFAULT_PLAYER = "splitswigs"
DEFAULT_VIEWPORT = (1920, 1080)
EXPECT_TIMEOUT_MS = 5000
READY_TIMEOUT_MS = 15000
GOTO_TIMEOUT_MS = 30000
STALL_PENDING_S = 5.0    # a data request still pending this long when the page gave up has stalled
STALL_SLOW_S = 10.0      # as has a finished one that took longer than this
STALL_OPTIONAL = ("/users/_fight-demand.json.gz",)   # the page works without these: never a stall
QUIET_S = 0.5            # a chart_updates count is read after this long with no request in flight and no new update
QUIET_CAP_S = 10.0       # a page still busy after this long is inconclusive

# Site build/render inputs: a branch touching any of these changes what visitors see. Matched as a prefix
# when the entry ends in "/", else as the exact path. Everything build_site.py / run.py read from the
# repo root (or import from tools/) is either here or in UI_EXCLUDED; tools/test_intent_check.py enforces it.
UI_PATHS = (
    "build_site.py", "run.py", "relic_rolls.py", "shop_prices_seed.py", "shop_balance.py", "dashboard.css", "js/", "site/", "vendor/",
    "badge_catalog.json", "card_versions.json", "encounter_slots.json", "event_catalog.json", "shop_prices.json",
    "relic_prices.json", "card_shop.json",
    "encounter_art/",
    "tools/game_builds.py", "tools/game_builds_policy.json", "tools/game_data_resolver.py",
    "tools/synergy_precision.py", "tools/power_curve/",
)
# Deliberately not UI, with the reason: ignored game data (never appears in a diff; changing it is a data
# refresh, covered by the rebuild flow), generated output, and what only a tool reads.
UI_EXCLUDED = (
    "card_data.json", "relic_data.json", "potion_data.json", "power_data.json", "card_variants.json",
    "enchantments_data.json", "fight_demand.json", "measured_runs.json",          # ignored game data
    "card_final", "card_portraits", "node_icons", "relic_images", "potion_images", "ui_icons", "thumbs",
    "pck_recover_full",                                                            # ignored art
    "dist", "local_data", "x",                                                     # output, local data, a probe
)


class IntentError(Exception):
    """The check could not run at all (Playwright missing, serve failed, stage not at the tip...)."""


# ---- the spec ----

def branch_slug(branch: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", branch.lower()).strip("-") or "branch"


def spec_path(branch: str) -> str:
    return f"intent-checks/{branch_slug(branch)}.json"


TOP_KEYS = {"branch", "summary", "acceptance", "player", "rederive", "reparse", "checks", "numbers"}
CHECK_KEYS = {"name", "path", "viewport", "ready_when", "steps", "expect", "upload_stub", "patch_runs", "hall_stub", "fight_demand_stub", "touch", "hold_months", "engine"}
ENGINES = ("chromium", "webkit")
UPLOAD_STAMP_RX = re.compile(r"\d{8}T\d{6}Z")  # never the whole name: its random suffix is a lookup token
STEP_KEYS = {"click", "tap", "select", "fill", "wait_for", "pick_files", "scroll", "swipe"}
EXPECT_OPS = {"count", "min", "max", "absent", "visible", "text", "attr", "topmost", "style"}
EXPECT_KEYS = EXPECT_OPS | {"selector", "new"}
REQUEST_KEYS = {"request", "min", "max", "new"}   # an expectation that counts requests instead of elements
CHART_KEYS = {"chart_updates", "min", "max", "new"}   # an expectation that counts one chart's updates
SLUG_RX = re.compile(r"^[A-Za-z0-9_.-]+$")
CSS_PROP_RX = re.compile(r"^-{0,2}[a-z][a-z0-9-]*$")   # the CSS spelling (font-size), not the DOM one (fontSize)


def _is_str(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _is_nat(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _unknown(where: str, obj: dict, allowed: set) -> list[str]:
    return [f"{where}: unknown key {k!r} (allowed: {', '.join(sorted(allowed))})" for k in obj if k not in allowed]


def _validate_step(where: str, s) -> list[str]:
    if not isinstance(s, dict):
        return [f"{where}: a step is an object like {{\"click\": \"selector\"}}"]
    out = _unknown(where, s, STEP_KEYS)
    ops = [k for k in s if k in STEP_KEYS]
    if len(ops) != 1:
        return out + [f"{where}: exactly one of click/tap/select/fill/wait_for/pick_files/scroll/swipe per step (got {len(ops)})"]
    k, v = ops[0], s[ops[0]]
    if k in ("click", "tap", "swipe", "wait_for", "pick_files"):
        if not _is_str(v):
            out.append(f"{where}: {k} needs a selector string")
    elif k == "scroll":
        if not (isinstance(v, list) and len(v) == 2 and _is_str(v[0]) and _is_nat(v[1]) and v[1] > 0):
            out.append(f"{where}: scroll needs [selector, pixels] with pixels a positive integer")
    elif not (isinstance(v, list) and len(v) == 2 and all(isinstance(x, str) for x in v) and _is_str(v[0])):
        out.append(f"{where}: {k} needs [selector, text]")
    return out


PATCH_KEYS = {"mod", "which"}
PATCH_WHICH = {"newest"}
ROLLS_PATCH_KEYS = {"relic_rolls", "which", "with"}   # which "linked": the newest run shared with that one player


def _validate_patch_runs(where: str, v) -> list[str]:
    if not isinstance(v, dict):
        return [f"{where}: patch_runs must be {{\"mod\": \"SpeedX\", \"which\": \"newest\"}}"]
    if "relic_rolls" in v:
        out = _unknown(f"{where} patch_runs", v, ROLLS_PATCH_KEYS)
        if not (isinstance(v["relic_rolls"], list) and v["relic_rolls"] and all(isinstance(c, dict) for c in v["relic_rolls"])):
            out.append(f"{where}: patch_runs.relic_rolls must be a non-empty list of chests")
        if not (isinstance(v.get("with"), str) and SLUG_RX.match(v["with"])):
            out.append(f"{where}: patch_runs.with must be a profile slug")
        if v.get("which") != "linked":
            out.append(f"{where}: patch_runs.which must be linked with relic_rolls")
        return out
    out = _unknown(f"{where} patch_runs", v, PATCH_KEYS)
    if not (isinstance(v.get("mod"), str) and SLUG_RX.match(v["mod"])):
        out.append(f"{where}: patch_runs.mod must be a mod id (letters, digits, _ . -)")
    if v.get("which") not in PATCH_WHICH:
        out.append(f"{where}: patch_runs.which must be one of {', '.join(sorted(PATCH_WHICH))}")
    return out


def _request_pattern(pattern: str, player: str) -> str:
    return pattern.replace("{player}", re.escape(player))


def _validate_request(where: str, e: dict) -> list[str]:
    out = _unknown(where, e, REQUEST_KEYS)
    if not _is_str(e["request"]):
        out.append(f"{where}: request must be a non-empty regular expression")
    else:
        try:
            re.compile(_request_pattern(e["request"], "player"))
        except re.error as ex:
            out.append(f"{where}: request is not a valid regular expression ({ex})")
    ops = [k for k in ("min", "max") if k in e]
    if len(ops) != 1:
        out.append(f"{where}: a request expectation needs exactly one of min, max (got {len(ops)})")
    elif not _is_nat(e[ops[0]]):
        out.append(f"{where}: {ops[0]} must be a non-negative integer")
    if "new" in e and not isinstance(e["new"], bool):
        out.append(f"{where}: new must be true or false")
    return out


def _validate_chart_updates(where: str, e: dict) -> list[str]:
    out = _unknown(where, e, CHART_KEYS)
    if not _is_str(e["chart_updates"]):
        out.append(f"{where}: chart_updates must be the css selector of a canvas")
    ops = [k for k in ("min", "max") if k in e]
    if len(ops) != 1:
        out.append(f"{where}: a chart_updates expectation needs exactly one of min, max (got {len(ops)})")
    elif not _is_nat(e[ops[0]]):
        out.append(f"{where}: {ops[0]} must be a non-negative integer")
    if "new" in e and not isinstance(e["new"], bool):
        out.append(f"{where}: new must be true or false")
    return out


HALL_KEYS = {"v", "built", "chars", "feats", "views", "flawless", "streaks", "a10", "a10_by"}   # infra/lambda/ingest/hall.py build()


def _validate_hall_stub(where: str, v) -> list[str]:
    if not (isinstance(v, dict) and isinstance(v.get("feats"), dict)):
        return [f"{where}: hall_stub is the users/_hall.json.gz document: an object with a \"feats\" object"]
    return _unknown(f"{where} hall_stub", v, HALL_KEYS)


def _validate_demand_stub(where: str, v) -> list[str]:
    if not (isinstance(v, dict) and set(v) == {"encounters", "cuts"} and all(isinstance(x, dict) and x for x in v.values())):
        return [f"{where}: fight_demand_stub is the fight figures the page reads: non-empty \"encounters\" and \"cuts\" "
                "objects, nothing else"]
    return []


def _validate_expect(where: str, e) -> list[str]:
    if not isinstance(e, dict):
        return [f"{where}: an expectation is an object like {{\"selector\": \"...\", \"count\": 1}}"]
    if "request" in e:
        return _validate_request(where, e)
    if "chart_updates" in e:
        return _validate_chart_updates(where, e)
    out = _unknown(where, e, EXPECT_KEYS)
    if not _is_str(e.get("selector")):
        out.append(f"{where}: selector must be a non-empty string")
    ops = [k for k in e if k in EXPECT_OPS]
    if len(ops) != 1:
        return out + [f"{where}: exactly one operator of {', '.join(sorted(EXPECT_OPS))} (got {len(ops)})"]
    op, v = ops[0], e[ops[0]]
    if op in ("count", "min", "max") and not _is_nat(v):
        out.append(f"{where}: {op} must be a non-negative integer")
    elif op in ("absent", "visible", "topmost") and v is not True:
        out.append(f"{where}: {op} must be true")
    elif op == "text" and not _is_str(v):
        out.append(f"{where}: text must be a non-empty string")
    elif op == "attr" and not (isinstance(v, list) and len(v) == 2 and all(isinstance(x, str) for x in v) and _is_str(v[0])):
        out.append(f"{where}: attr must be [name, value]")
    elif op == "style" and not (isinstance(v, list) and len(v) == 2 and all(_is_str(x) for x in v) and CSS_PROP_RX.match(v[0])):
        out.append(f"{where}: style must be [css-property, computed value]")
    if "new" in e and not isinstance(e["new"], bool):
        out.append(f"{where}: new must be true or false")
    return out


def _validate_reparse(obj: dict) -> list[str]:
    v = obj["reparse"]
    if not isinstance(v, dict):
        return ["spec: reparse must be {\"uploads\": [\"<upload timestamp>\"]}"]
    out = _unknown("spec reparse", v, {"uploads"})
    ups = v.get("uploads")
    if not (isinstance(ups, list) and ups and all(isinstance(u, str) and UPLOAD_STAMP_RX.fullmatch(u) for u in ups)):
        out.append("spec: reparse.uploads must be a non-empty list of upload timestamps like 20260101T000000Z "
                   "(not the file name: its suffix is a lookup token, and no Steam id goes in the spec)")
    if obj.get("rederive") is not True:
        out.append("spec: reparse needs \"rederive\": true")
    return out


def reparse_uploads(spec: dict) -> list[str]:
    """The raw upload timestamps a validated spec asks the local runs to re-parse (empty without "reparse")."""
    return list((spec.get("reparse") or {}).get("uploads", ()))


def validate_spec(obj, branch: str) -> list[str]:
    """Every problem with a parsed spec (an empty list = valid). A typo in a key or operator is an error."""
    if not isinstance(obj, dict):
        return ["the spec must be a JSON object"]
    out = _unknown("spec", obj, TOP_KEYS)
    if obj.get("branch") != branch:
        out.append(f"spec: branch is {obj.get('branch')!r}, must be exactly {branch!r}")
    if not _is_str(obj.get("summary")):
        out.append("spec: summary must be a one-line string: what changes for the user")
    acc = obj.get("acceptance")
    if not (isinstance(acc, list) and acc and all(_is_str(a) for a in acc)):
        out.append("spec: acceptance must be a non-empty list of plain-language criteria")
    if "player" in obj and not (isinstance(obj["player"], str) and SLUG_RX.match(obj["player"])):
        out.append("spec: player must be a profile slug")
    if "rederive" in obj and not isinstance(obj["rederive"], bool):
        out.append("spec: rederive must be true or false")
    if "reparse" in obj:
        out += _validate_reparse(obj)
    if "numbers" in obj:   # not required here: queued and released specs without it are read again at every stage
        numbers = obj["numbers"]
        if numbers != "none" and not (isinstance(numbers, list) and numbers and all(_is_str(n) for n in numbers)):
            out.append('spec: numbers must be "none" or a non-empty list of "<page> | <figure>" strings')
    checks = obj.get("checks")
    if not (isinstance(checks, list) and checks):
        return out + ["spec: checks must be a non-empty list"]
    new = 0
    for i, c in enumerate(checks):
        name = c.get("name") if isinstance(c, dict) else None
        where = f"check {i + 1}" + (f" ({name})" if _is_str(name) else "")
        if not isinstance(c, dict):
            out.append(f"{where}: a check is an object")
            continue
        out += _unknown(where, c, CHECK_KEYS)
        if "upload_stub" in c and not (isinstance(c["upload_stub"], dict) and isinstance(c["upload_stub"].get("files"), list)):
            out.append(f"{where}: upload_stub needs {{\"files\": [{{\"name\", \"text\"}}], \"result\": {{...}}}}")
        if "patch_runs" in c:
            out += _validate_patch_runs(where, c["patch_runs"])
        if "hall_stub" in c:
            out += _validate_hall_stub(where, c["hall_stub"])
        if "fight_demand_stub" in c:
            out += _validate_demand_stub(where, c["fight_demand_stub"])
        if "touch" in c and not isinstance(c["touch"], bool):
            out.append(f"{where}: touch must be true or false")
        if "hold_months" in c and not isinstance(c["hold_months"], bool):
            out.append(f"{where}: hold_months must be true or false")
        if "engine" in c and c["engine"] not in ENGINES:
            out.append(f"{where}: engine must be one of {', '.join(ENGINES)}")
        if not _is_str(c.get("name")):
            out.append(f"{where}: name must be a non-empty string")
        path = c.get("path")
        if not (_is_str(path) and path.startswith("/")):
            out.append(f"{where}: path must be a string starting with /")
        elif set(re.findall(r"\{([^}]*)\}", path)) - {"player"}:
            out.append(f"{where}: path may only use the {{player}} placeholder")
        vp = c.get("viewport")
        if "viewport" in c and not (isinstance(vp, list) and len(vp) == 2 and all(isinstance(x, int) and not isinstance(x, bool) and x > 0 for x in vp)):
            out.append(f"{where}: viewport must be [width, height]")
        if not _is_str(c.get("ready_when")):
            out.append(f"{where}: ready_when is required: a selector that is visible only once the page has loaded the data "
                       "(a positive state, so a negative assertion can never pass on an empty page)")
        steps = c.get("steps", [])
        if not isinstance(steps, list):
            out.append(f"{where}: steps must be a list")
        else:
            for j, s in enumerate(steps):
                out += _validate_step(f"{where} step {j + 1}", s)
                if isinstance(s, dict) and "swipe" in s and c.get("touch") is not True:
                    out.append(f"{where} step {j + 1}: swipe needs \"touch\": true on the check")
                if isinstance(s, dict) and "swipe" in s and c.get("engine") == "webkit":
                    out.append(f"{where} step {j + 1}: swipe is Chromium only")
        exp = c.get("expect")
        if not (isinstance(exp, list) and exp):
            out.append(f"{where}: expect must hold at least one expectation")
        else:
            for j, e in enumerate(exp):
                out += _validate_expect(f"{where} expectation {j + 1}", e)
                if isinstance(e, dict) and e.get("new") is True:
                    new += 1
    if not new:
        out.append("spec: at least one expectation must carry \"new\": true (name what is new: it must fail on the baseline build)")
    return out


def load_spec(text: str, branch: str) -> tuple[dict | None, list[str]]:
    """Parse and validate spec text: (the spec, problems)."""
    try:
        obj = json.loads(text)
    except ValueError as e:
        return None, [f"not valid JSON: {e}"]
    problems = validate_spec(obj, branch)
    return (obj if not problems else None), problems


def spec_stats(obj: dict) -> dict:
    return {"checks": [c["name"] for c in obj["checks"]], "acceptance": list(obj["acceptance"])}


# ---- is this branch a UI change ----

def _git(repo, *args) -> str:
    p = subprocess.run(["git", *args], cwd=repo, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if p.returncode != 0:
        raise IntentError(f"git {' '.join(args)} failed: {(p.stderr or p.stdout).strip()[:300]}")
    return p.stdout


def is_ui_path(path: str) -> bool:
    return any(path == p or (p.endswith("/") and path.startswith(p)) for p in UI_PATHS)


def ui_files_changed(repo, base: str, sha: str) -> list[str]:
    """UI paths touched between merge-base(base, sha) and sha. Renames count as a delete plus an add, so
    both sides are seen; deletions count."""
    mb = _git(repo, "merge-base", base, sha).strip()
    out = _git(repo, "diff", "--name-status", "--no-renames", f"{mb}..{sha}")
    names = []
    for line in out.splitlines():
        parts = line.split("\t")
        names += parts[1:]
    return sorted({n for n in names if is_ui_path(n)})


# ---- the stages ----

def main_checkout(repo) -> Path:
    common = Path(_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
    return common.parent


def gamma_cookie(repo=None) -> str:
    """A short-lived signed gamma session, minted in memory from the main checkout's private
    infra/cdk.context.json (same as tools/deploy.py's site check). Never printed, never in argv."""
    main = main_checkout(repo or Path.cwd())
    f = main / "infra" / "cdk.context.json"
    try:
        config = json.loads(f.read_text(encoding="utf-8"))
        payload = config["gammaAllowedSteamIds"][0] + "." + str(int(time.time()) + 3600)
        return payload + "." + hmac.new(config["gammaSessionSecret"].encode(), payload.encode(), hashlib.sha256).hexdigest()
    except (OSError, ValueError, KeyError, IndexError):
        raise IntentError(f"gamma is behind the login gate and {f} gives no session (the file or its "
                          "gammaAllowedSteamIds / gammaSessionSecret is missing)")


def wait_for_sha(read, tip: str, minutes: float, say=print, sleep=time.sleep, clock=time.monotonic,
                 every: float = 15.0) -> tuple[bool, str]:
    """Poll `read()` (the commit a stage serves; may raise) until it equals `tip`, for up to `minutes`.
    Identity only: nothing is asserted or re-run here. Returns (reached, what was last seen)."""
    end = clock() + minutes * 60
    seen = "nothing read yet"
    while True:
        try:
            got = read()
            seen = f"serves {got[:7]}"
            if got == tip:
                return True, seen
        except Exception as e:  # the stamp unreadable now: keep polling until the deadline
            seen = f"unreadable ({e})"
        if clock() >= end:
            return False, seen
        say(f"intent: waiting for the stage to serve {tip[:7]} ({seen})")
        sleep(every)


def _python(main: Path) -> str:
    py = main / "infra" / ".venv" / ("Scripts" if os.name == "nt" else "bin") / ("python.exe" if os.name == "nt" else "python")
    return str(py) if py.is_file() else sys.executable


PREP = ("import sys\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, 'tools')\n"
        "import preview\n"
        "main = Path(sys.argv[1])\n"
        "files, art = preview.borrowed_names(main)\n"
        "preview.sync_inputs(main, preview.ROOT, files)\n"
        "preview.build(preview.venv_python(main), main, art)\n")


def _kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
    else:
        proc.terminate()
    with contextlib.suppress(Exception):
        proc.wait(timeout=15)


SCRATCH_ROOT = Path(os.environ.get("SMS_INTENT_SCRATCH") or r"D:\smst-intent-scratch")
# Runs in the worktree. With upload files (a spec's "reparse") each of those raw uploads first goes through the
# worktree's own ingest (handler.process_upload), which replaces just the runs it holds in the scratch profile.
# The parser needs the game data a fresh worktree lacks, so it is borrowed first, as the build does; Steam is
# never asked.
REDERIVE = ("import sys, json\n"
            "from pathlib import Path\n"
            "wt, root, sid, slug, main = sys.argv[1:6]\n"
            "uploads = sys.argv[6:]\n"
            "sys.path[:0] = [wt, wt + '/infra/lambda/ingest', wt + '/tools', wt + '/tools/power_curve']\n"
            "if uploads:\n"
            "    import preview\n"
            "    preview.sync_inputs(Path(main), preview.ROOT, preview.borrowed_names(Path(main))[0])\n"
            "import handler, rebuild_profiles as rp\n"
            "store = handler.DirStore(root)\n"
            "handler.steam_branches = lambda: {}\n"
            "for name in sorted(uploads):\n"
            "    got = handler.process_upload('raw/%s/%s' % (sid, name), store, lookup_name=lambda _: None) or {}\n"
            "    stamp = name.split('-')[0]\n"
            "    if got.get('held') or got.get('rejected'):\n"
            "        sys.exit('re-parsing upload %s left runs out: %d held, %d rejected'\n"
            "                 % (stamp, got.get('held', 0), got.get('rejected', 0)))\n"
            "    if got.get('status') != 'done' or got.get('slug') != slug or not got.get('added', 0) + got.get('duplicates', 0):\n"
            "        sys.exit('re-parsing upload %s gave no run of this profile: %s' % (stamp, got))\n"
            "print(json.dumps(rp.rederive_measured(store, sid, slug, redo=True)))\n")


def _steam_id_of(main: Path, slug: str) -> str:
    """The Steam id behind a profile slug, from the main checkout's local ids/ (never printed)."""
    for f in (main / "local_data" / "ids").glob("*.json.gz"):
        try:
            with gzip.open(f, "rt", encoding="utf-8") as fh:
                if json.load(fh).get("slug") == slug:
                    return f.name.split(".")[0]
        except (OSError, ValueError, AttributeError):
            continue
    raise IntentError(f"rederive: no local ids/ entry maps to the profile {slug!r} under {main / 'local_data'}")


@contextlib.contextmanager
def rederived_users(worktree, player: str, slug: str, label: str, scratch_root=None, reparse=()):
    """A scratch copy of `player`'s stored profile and event logs, re-derived with `worktree`'s OWN code (a subprocess
    in the worktree: the baseline's reading for the baseline, the branch's for the branch), yielded as a users folder
    for SMS_LOCAL_USERS. Lives at <scratch>/<slug>/<label>, created fresh and removed afterwards; the main checkout's
    local_data is only read. `reparse` gives the timestamps of raw uploads under local_data/raw/<the player's id>/ to
    re-parse into the copy first; each must match exactly one file. Anything that stops either step raises IntentError: never a pass."""
    wt = Path(worktree).resolve()
    main = main_checkout(wt)
    root = Path(scratch_root) if scratch_root else SCRATCH_ROOT
    if not root.parent.exists():
        raise IntentError(f"rederive: the scratch folder {root} cannot be made (its drive is missing); set SMS_INTENT_SCRATCH")
    dest = root / slug / label
    if dest.exists():
        shutil.rmtree(dest)
    try:
        src_users = Path(os.environ.get("SMS_LOCAL_USERS") or main / "local_data" / "users")
        sid = _steam_id_of(main, player)
        logs = main / "local_data" / "telemetry" / sid
        if not (src_users / f"{player}.json.gz").is_file() or not logs.is_dir():
            raise IntentError(f"rederive: {player} has no stored profile or no stored event logs under {main / 'local_data'}")
        raw = main / "local_data" / "raw" / sid
        uploads = []
        for stamp in reparse:
            found = sorted(f.name for f in raw.glob(f"{stamp}-*.ndjson.gz"))
            if not found:
                raise IntentError(f"reparse: no raw upload {stamp} for {player}. Copy the file starting {stamp}- from "
                                  f"raw/<{player}'s Steam id>/ in the data bucket (or a pinned copy of it) to "
                                  f"{main / 'local_data' / 'raw'}{os.sep}<that id>{os.sep}")
            if len(found) > 1:
                raise IntentError(f"reparse: {len(found)} raw uploads of {player} start {stamp}; exactly one must. "
                                  f"Move the others out of the raw folder")
            uploads += found
        (dest / "users").mkdir(parents=True)
        for f in src_users.iterdir():
            if f.is_file() and (f.name.startswith("_") or f.name.startswith(player + ".")):
                shutil.copy2(f, dest / "users" / f.name)
        shutil.copytree(src_users / player, dest / "users" / player)
        shutil.copytree(logs, dest / "telemetry" / sid)
        if reparse:
            (dest / "raw" / sid).mkdir(parents=True)
            (dest / "ids").mkdir()
            for f in (main / "local_data" / "ids").glob(f"{sid}.*"):  # how ingest finds the profile
                shutil.copy2(f, dest / "ids" / f.name)
            for name in uploads:
                shutil.copy2(raw / name, dest / "raw" / sid / name)
            for extra in ("coop", "builds"):  # what ingest reads besides the profile: partner games, game versions
                if (main / "local_data" / extra).is_dir():
                    shutil.copytree(main / "local_data" / extra, dest / extra)
        p = subprocess.run([_python(main), "-c", REDERIVE, str(wt), str(dest), sid, player, str(main), *uploads], cwd=wt,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace")
        try:
            got = json.loads(p.stdout.strip().splitlines()[-1]) if p.returncode == 0 and p.stdout.strip() else None
        except ValueError:
            got = None
        if not isinstance(got, dict):
            tail = "\n".join(((p.stderr or "") + (p.stdout or "")).replace(sid, "<id>").strip().splitlines()[-6:])
            for name in uploads:  # this can end up in a shared report: the suffix stays on this machine
                tail = tail.replace(name.split(".")[0], name.split("-")[0])
            raise IntentError(f"rederive: re-deriving {player} with {wt}'s own code failed (exit {p.returncode}):\n{tail}")
        if got.get("errors") or got.get("exhausted") or not got.get("runs"):
            raise IntentError(f"rederive: re-deriving {player} with {wt}'s own code did not read every log: {got}")
        yield dest / "users"
    finally:
        if dest.exists() and root in dest.parents:
            shutil.rmtree(dest, ignore_errors=True)
        with contextlib.suppress(OSError):
            dest.parent.rmdir()  # the slug folder, once its last copy is gone


@contextlib.contextmanager
def serve_local(worktree, players=(), startup_s: float = 180.0, *, rederive: bool = False, slug: str = "intent",
                label: str = "branch", reparse=()):
    """As _serve_local. With `rederive` (a spec's "rederive": true) the first player's stored profile is copied to a
    scratch folder and re-derived with the worktree's own code first (rederived_users), and the build is served from
    that copy; without it nothing changes. `reparse` (a spec's "reparse") is passed on to rederived_users."""
    if not rederive:
        with _serve_local(worktree, players, startup_s) as url:
            yield url
        return
    player = (players or (DEFAULT_PLAYER,))[0]
    with rederived_users(worktree, player, slug, label, reparse=reparse) as users, _serve_local(worktree, players, startup_s, users) as url:
        yield url


def merge_results(a: "Result", b: "Result") -> "Result":
    """One verdict from two runs of the same release (plain specs, then re-derived ones)."""
    return Result(ok=a.ok and b.ok, inconclusive=a.inconclusive or b.inconclusive, failures=a.failures + b.failures,
                  checks=a.checks + b.checks, passed=a.passed + b.passed, shots=a.shots + b.shots,
                  retries=a.retries + b.retries)


@contextlib.contextmanager
def _serve_local(worktree, players=(), startup_s: float = 180.0, users_dir=None):
    """Build `worktree`'s site with its own code (tools/preview.py's borrowing of the main checkout's ignored
    data, no links) and serve it with its own tools/serve_site.py on a free port; yield the base URL, stop the
    server after. Refuses loudly (IntentError) when an input is missing; never skips."""
    wt = Path(worktree).resolve()
    main = main_checkout(wt)
    missing = [p.relative_to(wt).as_posix() for p in (wt / "tools" / "preview.py", wt / "tools" / "serve_site.py", wt / "build_site.py")
               if not p.is_file()]
    if missing:
        raise IntentError(f"cannot serve {wt}: missing {', '.join(missing)}")
    users = Path(users_dir) if users_dir else Path(os.environ.get("SMS_LOCAL_USERS") or (wt / "local_data" / "users"
                 if (wt / "local_data" / "users").is_dir() else main / "local_data" / "users"))
    absent = [p for p in players if not (users / f"{p}.json.gz").is_file()]
    if absent:
        raise IntentError(f"local data is missing the profile(s) {', '.join(absent)} under {users}: the check needs a player "
                          "with the data it asserts on (set \"player\" in the spec, or add the profile to local_data/users)")
    if not (main / "fight_demand.json").is_file():
        raise IntentError(f"{main / 'fight_demand.json'} is missing: the build embeds it (python tools/preview.py in the main checkout fetches it)")
    py = _python(main)
    env = dict(os.environ, SMS_LOCAL_USERS=str(users))
    p = subprocess.run([py, "-c", PREP, str(main)], cwd=wt, env=env, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        tail = "\n".join(((p.stdout or "") + (p.stderr or "")).strip().splitlines()[-8:])
        raise IntentError(f"building {wt} failed (exit {p.returncode}); a stale fight_demand.json is refreshed by "
                          f"python tools/preview.py in the main checkout:\n{tail}")
    fd, pf = tempfile.mkstemp(prefix="intent-port-", suffix=".txt")
    os.close(fd)
    os.unlink(pf)
    log = tempfile.TemporaryFile()
    kw = {"creationflags": 0x08000000 | 0x00000200} if os.name == "nt" else {"start_new_session": True}
    proc = subprocess.Popen([py, str(wt / "tools" / "serve_site.py"), "--port", "0", "--port-file", pf, "--no-takeover",
                             "--fallback-root", str(main)], cwd=wt, env=env, stdin=subprocess.DEVNULL,
                            stdout=log, stderr=log, close_fds=True, **kw)
    try:
        end, url = time.monotonic() + startup_s, None
        while time.monotonic() < end:
            if proc.poll() is not None:
                log.seek(0)
                raise IntentError(f"the server for {wt} exited ({proc.returncode}): "
                                  + log.read().decode("utf-8", "replace")[-600:])
            if os.path.isfile(pf):
                txt = Path(pf).read_text(encoding="utf-8").strip()
                if txt.isdigit():
                    try:
                        with urllib.request.urlopen(f"http://127.0.0.1:{txt}/", timeout=10) as r:
                            if r.status == 200:
                                url = f"http://127.0.0.1:{txt}"
                                break
                    except (OSError, urllib.error.URLError):
                        pass
            time.sleep(0.4)
        if not url:
            raise IntentError(f"the server for {wt} did not answer within {startup_s:.0f} s")
        yield url
    finally:
        _kill_tree(proc)
        log.close()
        with contextlib.suppress(OSError):
            os.unlink(pf)


# ---- the runner ----

@dataclass
class Result:
    ok: bool = True
    inconclusive: bool = False
    failures: list = field(default_factory=list)
    checks: int = 0
    passed: int = 0
    shots: list = field(default_factory=list)
    retries: int = 0

    def fail(self, line: str, inconclusive: bool = False) -> None:
        self.ok = False
        self.inconclusive = self.inconclusive or inconclusive
        self.failures.append(("inconclusive: " if inconclusive else "") + line)


def _poll(fn, timeout_ms: int):
    end = time.monotonic() + timeout_ms / 1000
    while True:
        ok, obs = fn()
        if ok or time.monotonic() >= end:
            return ok, obs
        time.sleep(0.1)


# Sets scrollTop at once ("instant" overrides CSS smooth scrolling); returns [before, after].
SCROLL_JS = """(el, top) => {
  const before = el.scrollTop;
  el.scrollTo({top, behavior: 'instant'});
  return [before, el.scrollTop];
}"""
# Hit-tests a grid of points about 4px apart over the element's box clipped to the viewport, inset from each edge
# by 6px (a quarter of a smaller box) so an ancestor's rounded corners and border do not count as a cover.
TOPMOST_JS = """el => {
  el.scrollIntoView({block: 'nearest', inline: 'nearest', behavior: 'instant'});
  const r = el.getBoundingClientRect();
  const left = Math.max(r.left, 0), right = Math.min(r.right, document.documentElement.clientWidth);
  const top = Math.max(r.top, 0), bottom = Math.min(r.bottom, document.documentElement.clientHeight);
  const w = right - left, h = bottom - top;
  if (!(w > 0 && h > 0)) return {ok: false, why: `no area on screen (${w}x${h})`};
  const ix = Math.min(6, w / 4), iy = Math.min(6, h / 4);
  const cols = Math.min(Math.ceil((w - 2 * ix) / 4), 200), rows = Math.min(Math.ceil((h - 2 * iy) / 4), 100);
  const name = n => n.tagName.toLowerCase() + (n.id ? '#' + n.id : '')
    + [...n.classList].map(c => '.' + c).join('');
  let points = 0;
  for (let j = 0; j <= rows; j++) {
    for (let i = 0; i <= cols; i++) {
      const x = left + ix + i * (w - 2 * ix) / cols, y = top + iy + j * (h - 2 * iy) / rows;
      const hit = document.elementFromPoint(x, y);
      points++;
      if (!hit || !el.contains(hit))
        return {ok: false, why: `covered by ${hit ? name(hit) : 'nothing'} at (${Math.round(x)}, ${Math.round(y)})`};
    }
  }
  return points ? {ok: true, why: `topmost at all ${points} points`} : {ok: false, why: 'no points sampled'};
}"""


def swipe(page, selector: str) -> None:
    """One finger, 120 px up, from the centre of the first match, as real touch input (Chromium's CDP)."""
    target = page.locator(selector).first
    target.wait_for(state="visible", timeout=EXPECT_TIMEOUT_MS)
    box = target.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    w, h = page.viewport_size["width"], page.viewport_size["height"]
    if not (0 <= x < w and 0 <= y < h):
        raise RuntimeError(f"it is off screen (its centre is at {x:.0f}, {y:.0f} in a {w}x{h} viewport)")
    cdp = page.context.new_cdp_session(page)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
    for k in range(1, 7):
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x, "y": y - 20 * k}]})
        page.wait_for_timeout(16)
    page.wait_for_timeout(100)  # the finger rests, or the page flings on and the next tap only stops it
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    cdp.detach()
    page.wait_for_timeout(200)


def _record_requests(page, url: str) -> list[str]:
    """A list that fills with the path and query of each same-origin request the page makes. Nothing else about a
    request is kept, and no query of a sign-in path. Listening leaves the browser cache on; page.route would not."""
    origin = urllib.parse.urlsplit(url)[:2]
    seen = []

    def started(request):
        u = urllib.parse.urlsplit(request.url)
        if u[:2] == origin:
            seen.append(u.path + (f"?{u.query}" if u.query and not u.path.startswith("/auth/") else ""))
    page.on("request", started)
    return seen


# Installed before any page script. It catches the page setting window.Chart (the UMD build assigns it), wraps
# Chart.prototype.update (subclasses inherit it) and counts per canvas id, or per element without one. The counts
# live in this closure; the one way to them is a read-only property under a name made up for this check.
CHART_HOOK_JS = """(() => {
  let Lib, hooked = false;
  const wrapped = new WeakSet(), byId = new Map(), byElement = new WeakMap();
  const bump = (map, k) => map.set(k, (map.get(k) || 0) + 1);
  const hook = lib => {
    const proto = lib && lib.prototype;
    if (!proto || typeof proto.update !== 'function') return;
    hooked = true;
    if (wrapped.has(proto)) return;
    wrapped.add(proto);
    const update = proto.update;
    proto.update = function (...args) {
      const c = this.canvas;
      if (c) c.id ? bump(byId, c.id) : bump(byElement, c);
      return update.apply(this, args);
    };
  };
  Object.defineProperty(window, 'Chart', {
    configurable: true, enumerable: true, get: () => Lib, set: v => { Lib = v; hook(v); }});
  Object.defineProperty(window, '__KEY__', {value: selector => {
    const el = document.querySelector(selector);
    const canvas = el instanceof HTMLCanvasElement;
    return {found: !!el, canvas, hooked,
            count: canvas ? (el.id ? byId.get(el.id) : byElement.get(el)) || 0 : 0,
            chart: canvas && !!(Lib && Lib.getChart && Lib.getChart(el))};
  }});
})();"""


class CountError(Exception):
    """A chart_updates count that could not be measured: never a pass, and never a baseline's expected failure."""

    def __init__(self, op: str, want: int, got: int, why: str, inconclusive: bool):
        super().__init__(f"{op} expected {want!r}, observed {got!r}: {why}")
        self.inconclusive = inconclusive


class ChartUpdates:
    """The Chart.js update counter of one check's page. Make it before the page loads."""

    def __init__(self, page, url: str, ignore: re.Pattern | None = None):
        self.page = page
        self.key = "__intentCharts" + secrets.token_hex(8)
        self.busy = set()                  # same-origin requests in flight
        self.measured = {}                 # selector -> (what was read, quiet): one measurement per check
        self.moved = time.monotonic()      # when one last started or ended
        origin = urllib.parse.urlsplit(url)[:2]

        def started(request):
            if urllib.parse.urlsplit(request.url)[:2] == origin and not (ignore and ignore.search(request.url)):
                self.busy.add(request)
                self.moved = time.monotonic()

        def ended(request):
            if request in self.busy:
                self.busy.discard(request)
                self.moved = time.monotonic()
        page.on("request", started)
        page.on("requestfinished", ended)
        page.on("requestfailed", ended)
        page.add_init_script(CHART_HOOK_JS.replace("__KEY__", self.key))

    def _read(self, selector: str) -> dict:
        return self.page.evaluate("([key, s]) => window[key] ? window[key](s) : null", [self.key, selector]) or {
            "found": True, "canvas": True, "hooked": False, "count": 0, "chart": False}

    def _settle(self, selector: str) -> tuple[dict, bool]:
        """(what was read, whether the page went quiet), waiting for the quiet or the cap."""
        end = time.monotonic() + QUIET_CAP_S
        got, since = None, time.monotonic()
        while True:
            now_got = self._read(selector)
            now = time.monotonic()
            if now_got != got:
                got, since = now_got, now
            quiet = not self.busy and now - max(since, self.moved) >= QUIET_S
            if quiet or now >= end:
                return got, quiet
            self.page.wait_for_timeout(50)   # also lets Playwright deliver the request events that are waiting

    def evaluate(self, e: dict):
        """(ok, operator, limit, count), from the selector's one quiet read; CountError when there is no true count:
        a count stands only while a live chart is on the canvas."""
        op = "min" if "min" in e else "max"
        selector = e["chart_updates"]
        if selector not in self.measured:
            self.measured[selector] = self._settle(selector)
        got, quiet = self.measured[selector]
        n = got["count"]
        why = (f"the page was not quiet within {QUIET_CAP_S:g} s" if not quiet
               else "the canvas is not on the page" if not got["found"]
               else "the selector matches something that is not a canvas" if not got["canvas"]
               else "the count hook did not install (the page never set window.Chart)" if not got["hooked"]
               else "no chart was ever built on it" if not n and not got["chart"]
               else "no live chart is on the canvas (it was destroyed and left blank)" if not got["chart"]
               else "a chart is on it but no update was counted" if not n
               else None)
        if why:
            raise CountError(op, e[op], n, why, not quiet)
        return (n >= e[op] if op == "min" else n <= e[op]), op, e[op], n


def evaluate(page, e: dict, timeout_ms: int | None = None, requests: list[str] | None = None, player: str = DEFAULT_PLAYER,
             charts: ChartUpdates | None = None):
    """One expectation against the page: (ok, operator, expected, observed). Auto-waits up to timeout_ms.
    `requests` is _record_requests' list, for a "request" expectation; `charts` for a "chart_updates" one."""
    timeout_ms = EXPECT_TIMEOUT_MS if timeout_ms is None else timeout_ms
    if "chart_updates" in e:
        return charts.evaluate(e)
    if "request" in e:
        rx = re.compile(_request_pattern(e["request"], player))
        op = "min" if "min" in e else "max"

        def counted():
            page.wait_for_timeout(1)   # lets Playwright deliver the request events that are waiting
            n = sum(1 for r in requests if rx.search(r))
            return (n >= e[op] if op == "min" else n <= e[op]), n
        ok, obs = _poll(counted, timeout_ms)
        return ok, op, e[op], obs
    loc = page.locator(e["selector"])
    if "count" in e:
        ok, obs = _poll(lambda: (loc.count() == e["count"], loc.count()), timeout_ms)
        return ok, "count", e["count"], obs
    if "min" in e:
        ok, obs = _poll(lambda: (loc.count() >= e["min"], loc.count()), timeout_ms)
        return ok, "min", e["min"], obs
    if "max" in e:
        ok, obs = _poll(lambda: (loc.count() <= e["max"], loc.count()), timeout_ms)
        return ok, "max", e["max"], obs
    if "absent" in e:
        ok, obs = _poll(lambda: (loc.count() == 0, loc.count()), timeout_ms)
        return ok, "absent", "0 matches", f"{obs} match(es)"
    if "visible" in e:
        ok, obs = _poll(lambda: (loc.count() > 0 and loc.first.is_visible(), loc.count()), timeout_ms)
        return ok, "visible", "a visible match", f"{obs} match(es), first {'visible' if ok else 'not visible or none'}"
    if "text" in e:
        def seen():
            texts = [t.strip() for t in loc.all_inner_texts()]
            return any(e["text"] in t for t in texts), texts
        ok, obs = _poll(seen, timeout_ms)
        return ok, "text", e["text"], (" | ".join(obs))[:200] or "(no match)"
    if "topmost" in e:
        def on_top():
            if not (loc.count() > 0 and loc.first.is_visible()):
                return False, "no visible match"
            got = loc.first.evaluate(TOPMOST_JS, timeout=timeout_ms)
            return got["ok"], got["why"]
        ok, obs = _poll(on_top, timeout_ms)
        return ok, "topmost", "nothing painted over it", obs
    if "style" in e:
        prop, want = e["style"]

        def styled():
            if not loc.count():
                return False, "(no match)"
            got = loc.first.evaluate("(el, p) => getComputedStyle(el).getPropertyValue(p)", prop, timeout=timeout_ms)
            return got == want, repr(got)
        ok, obs = _poll(styled, timeout_ms)
        return ok, "style", f"{prop}={want!r}", f"{prop} {obs}"
    name, value = e["attr"]

    def attrs():
        vals = [loc.nth(i).get_attribute(name) for i in range(loc.count())]
        return value in vals, vals
    ok, obs = _poll(attrs, timeout_ms)
    return ok, "attr", f"{name}={value!r}", f"{name} values {obs!r}"


def _need_playwright():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise IntentError("Playwright is not installed: the intent check cannot run (it is never skipped). "
                          "Use infra\\.venv\\Scripts\\python.exe, or pip install playwright && playwright install chromium")
    return sync_playwright


class DataWatch:
    """A check page's run-data requests (same-origin /users/ paths ending .json or .json.gz), timed.
    `ignore` matches URLs the check holds on purpose: those are never a stall."""

    def __init__(self, page, url: str, ignore: re.Pattern | None = None):
        self.ignore = ignore
        self.origin = urllib.parse.urlsplit(url)[:2]
        self.requests = {}   # request -> {"file", "start", "end", "failed", "status"}
        self.page_error = False
        page.on("pageerror", self._threw)
        page.on("request", self._started)
        page.on("response", self._answered)
        page.on("requestfinished", lambda r: self._ended(r, False))
        page.on("requestfailed", lambda r: self._ended(r, r.failure or "failed"))

    def _started(self, request):
        u = urllib.parse.urlsplit(request.url)
        if (u[:2] == self.origin and u.path.startswith("/users/") and u.path.endswith((".json", ".json.gz"))
                and u.path not in STALL_OPTIONAL and not (self.ignore and self.ignore.search(request.url))):
            self.requests[request] = {"file": u.path, "start": time.monotonic(), "end": None, "failed": False, "status": 0}

    def _answered(self, response):
        if response.request in self.requests:
            self.requests[response.request]["status"] = response.status

    def _threw(self, error):
        self.page_error = True

    def _ended(self, request, failed):
        """`failed` is False, or request.failure. net::ERR_ABORTED is the page's own cancel, so it is forgotten."""
        if failed == "net::ERR_ABORTED":
            self.requests.pop(request, None)
        elif request in self.requests:
            self.requests[request].update(end=time.monotonic(), failed=bool(failed))

    def stalled(self) -> tuple[str, str] | None:
        """(file, what happened to it) for the worst stalled download right now, else None. A request the server
        answered with an HTTP error is never one, and after any HTTP 5xx or uncaught page error there is none."""
        if self.page_error or any(r["status"] >= 500 for r in self.requests.values()):
            return None
        now, found = time.monotonic(), []
        for r in self.requests.values():
            waited = (r["end"] or now) - r["start"]
            if r["status"] >= 400:
                continue
            if r["end"] is None:
                if waited > STALL_PENDING_S:
                    found.append((0, -waited, r["file"], f"had not arrived after {waited:.0f} s"))
            elif r["failed"]:
                found.append((1, -waited, r["file"], f"failed to download after {waited:.0f} s"))
            elif waited > STALL_SLOW_S:
                found.append((2, -waited, r["file"], f"took {waited:.0f} s to arrive"))
        return min(found)[2:] if found else None


def _launch(pw, engine: str):
    try:
        return getattr(pw, engine).launch()
    except Exception as e:
        raise IntentError(f"{engine} did not start, so the intent check cannot run (it is never skipped): "
                          f"{str(e).splitlines()[0][:160]}. Install it with: playwright install {engine}")


def run_spec(specs, base_url: str, *, cookie: str | None = None, shots_dir=None, baseline: bool = False,
             player_default: str = DEFAULT_PLAYER, keep_shots: bool = False) -> Result:
    """Run every check of every spec (dicts, already validated) against base_url. See the module docstring."""
    sync_playwright = _need_playwright()
    res = Result()
    base_url = base_url.rstrip("/")
    host = base_url.split("://", 1)[-1].split("/", 1)[0]
    shots = Path(shots_dir) if shots_dir else None
    if shots:
        shots.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browsers = {}   # engine -> its one browser, started by the first check that asks for it
        try:
            for spec in specs:
                slug = branch_slug(spec["branch"])
                player = spec.get("player") or player_default
                for chk in spec["checks"]:
                    res.checks += 1
                    before = len(res.failures)
                    url = base_url + chk["path"].replace("{player}", player)
                    label = f"{slug}: {chk['name']}"
                    w, h = chk.get("viewport") or DEFAULT_VIEWPORT
                    touch = bool(chk.get("touch"))
                    engine = chk.get("engine") or "chromium"
                    if engine not in browsers:
                        browsers[engine] = _launch(pw, engine)
                    browser = browsers[engine]
                    for first_try in (True, False):
                        context = browser.new_context(viewport={"width": w, "height": h}, has_touch=touch, is_mobile=touch)
                        if cookie and host == GAMMA_HOST:
                            context.add_cookies([{"name": COOKIE_NAME, "value": cookie, "url": f"https://{GAMMA_HOST}",
                                                  "secure": True, "httpOnly": True, "sameSite": "Lax"}])
                        page = context.new_page()
                        stall = None
                        held = _hold_months(page) if chk.get("hold_months") else []
                        try:
                            watch = DataWatch(page, url, MONTH_RX if chk.get("hold_months") else None)
                            stall = _run_check(page, chk, url, label, baseline, res, player, watch, first_try)
                        finally:
                            failed = len(res.failures) > before
                            if shots and (stall or failed or keep_shots):
                                end = "stalled" if stall else "fail" if failed else "ok"
                                f = shots / f"{slug}--{branch_slug(chk['name'])}--{end}.png"
                                with contextlib.suppress(Exception):
                                    page.screenshot(path=str(f))
                                    res.shots.append(str(f))
                            _drop_held(held)
                            context.close()
                        if not stall:
                            break
                        res.retries += 1
                        print(f"RETRY {label}: {url}: {stall[0]} {stall[1]}; loading the page once more", flush=True)
                    if len(res.failures) == before:
                        res.passed += 1
        finally:
            for browser in browsers.values():
                browser.close()
    return res


def _stub_upload(page, stub: dict, url: str = "") -> str:
    """Answer the upload page's network calls (sign-in check, upload URL, the S3 post,
    the result poll) so its steps can be driven on any stage without a real sign-in or
    a real upload. `stub`: {"files": [{"name", "text"}], "result": {...} | null}.
    The fake upload host follows the page's scheme (https pages block http as mixed content).
    Returns a temp folder holding the files, for the pick_files step."""
    import tempfile
    from pathlib import Path
    scheme = "https" if url.startswith("https") else "http"
    folder = tempfile.mkdtemp(prefix="smst-intent-upload-")
    for f in stub.get("files", []):
        (Path(folder) / f["name"]).write_text(f["text"], encoding="utf-8")

    def answer(route):
        u = route.request.url.split("?")[0]
        path = "/" + u.split("//", 1)[-1].split("/", 1)[-1]
        def j(o, code=200):
            route.fulfill(status=code, content_type="application/json", body=json.dumps(o))
        if path == "/auth/me":
            return j({"steamId": "7656"})
        if path == "/auth/upload":
            return j({"url": f"{scheme}://upload-stub.test/up", "fields": {"k": "v"}, "uploadId": "U1", "maxBytes": 10**6, "slug": "stub"})
        if path == "/users/stub.json.gz":
            return j({}, 404)
        if path == "/users/_uploads/U1.json.gz":
            return j(stub["result"]) if stub.get("result") else j({}, 404)
        if "upload-stub.test" in u:
            return route.fulfill(status=204, body="")
        route.fallback()
    page.route("**/auth/me", answer)
    page.route("**/auth/upload", answer)
    page.route("**/users/stub.json.gz", answer)
    page.route("**/users/_uploads/U1.json.gz", answer)
    page.route(f"{scheme}://upload-stub.test/**", answer)
    return folder


# ---- Held month files ----
#
# `hold_months` leaves every month-file request of a check unanswered, so the page stays in its loading state on any
# stage. The held requests are aborted once the check's verdict and screenshot are taken.

MONTH_RX = re.compile(r"/users/[^/?]+/\d{4}-\d{2}\.json\.gz(\?.*)?$")


def _hold_months(page) -> list:
    """Leave every month-file request unanswered; returns the held routes, for _drop_held."""
    held = []
    page.route(MONTH_RX, lambda route: held.append(route))
    return held


def _drop_held(held: list) -> None:
    for route in held:
        with contextlib.suppress(Exception):
            route.abort()


def _stub_hall(page, doc: dict) -> dict:
    """Answer the Hall of Fame page's /users/_hall.json.gz request with `doc`, in the browser only. Returns a
    state dict whose `served` counts the answers (the caller fails the check when there was none)."""
    state = {"served": 0}

    def answer(route):
        state["served"] += 1
        route.fulfill(status=200, content_type="application/json", body=json.dumps(doc))
    page.route(re.compile(r"/users/_hall\.json\.gz(\?.*)?$"), answer)
    return state


# ---- Fixed fight figures ----
#
# `fight_demand_stub` gives a check its own winners' averages and rating cuts, which the live ones replace every night.
# The page reads them from two places: the bundle's catalog.json (all a local build has) and, on gamma and prod,
# /users/_fight-demand.json.gz, which replaces the catalog's. Both are answered in the browser only.

def _stub_demand(page, doc: dict) -> dict:
    """Serve `doc` as the page's fight figures. Returns a state dict: `served` counts the catalogs it went into (the
    caller fails the check when there was none), `error` holds the first reason it could not."""
    state = {"served": 0, "error": None}

    def live(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(doc))

    def catalog(route):
        try:
            real = route.fetch()
            got = json.loads(gunzip_if_needed(real.body()))
            got["fightDemand"] = doc
            route.fulfill(status=real.status, content_type="application/json", body=json.dumps(got).encode("utf-8"))
            state["served"] += 1
        except Exception as e:
            state["error"] = state["error"] or f"{type(e).__name__}: {str(e).splitlines()[0][:160] if str(e) else ''}"
            route.abort()   # never the bundled figures
    page.route(re.compile(r"/users/_fight-demand\.json\.gz(\?.*)?$"), live)
    page.route(re.compile(r"/catalog(\.[0-9a-f]+)?\.json(\?.*)?$"), catalog)
    return state


# ---- Patched runs ----
#
# `patch_runs` adds {"id": mod, "version": "1.0"} to the `mods` list of ONE run in the browser's in-flight copy of a
# profile's month file. Nothing is written to disk or S3. The site reads /users/<slug>.json.gz (the summary, whose
# "months" keys name the month files) and then /users/<slug>/<YYYY-MM>.json.gz with fetch(...).json(), which
# decodes gzip transparently, so the route serves the patched copy as plain JSON.

class PatchError(Exception):
    pass


def gunzip_if_needed(body: bytes) -> bytes:
    """The bytes of a response body, decompressed when it is still gzip (magic 1f 8b)."""
    return gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body


def newest_month(summary: dict) -> str:
    """The newest month key of a profile summary; PatchError when it lists none."""
    months = summary.get("months") if isinstance(summary, dict) else None
    if not (isinstance(months, dict) and months):
        raise PatchError("the profile summary lists no month files, so there is no run to patch")
    return sorted(months)[-1]


def patch_month(doc: dict, mod: str, which: str = "newest") -> dict:
    """A copy of a decoded month file whose newest run (highest ts, last on a tie) also lists `mod`.
    The original is untouched. PatchError when the file holds no run or `which` is unsupported."""
    if which != "newest":
        raise PatchError(f"unsupported which {which!r}")
    runs = doc.get("runs") if isinstance(doc, dict) else None
    if not (isinstance(runs, list) and runs):
        raise PatchError("the month file holds no run to patch")
    idx = max(range(len(runs)), key=lambda i: (runs[i].get("ts") or 0, i))
    out = json.loads(json.dumps(doc))
    run = out["runs"][idx]
    mods = [m for m in (run.get("mods") or []) if not (isinstance(m, dict) and m.get("id") == mod)]
    run["mods"] = mods + [{"id": mod, "version": "1.0"}]
    return out


def linked_ts(coop: dict, slug: str) -> int:
    """The newest of the player's runs that the _coop file links to `slug` and nobody else; PatchError when none."""
    runs = coop.get("runs") if isinstance(coop, dict) else None
    found = [int(ts) for ts, v in (runs or {}).items() if [w.get("slug") for w in v.get("with") or []] == [slug]]
    if not found:
        raise PatchError(f"no run of this profile is linked with only {slug}")
    return max(found)


def patch_rolls(doc: dict, ts: int, chests: list) -> dict | None:
    """A copy of a decoded month file whose run at `ts` has relicRolls = chests, or None when it holds no such run."""
    runs = doc.get("runs") if isinstance(doc, dict) else None
    if not any(r.get("ts") == ts for r in runs or []):
        return None
    out = json.loads(json.dumps(doc))
    next(r for r in out["runs"] if r.get("ts") == ts)["relicRolls"] = chests
    return out


def encode_gz(doc: dict) -> bytes:
    return gzip.compress(json.dumps(doc).encode("utf-8"))


def _patch_runs_route(page, url: str, player: str, cfg: dict) -> dict:
    """Install the month-file route for a check. Returns a state dict: `applied` counts patched files, `error` holds
    the first reason the patch could not be made (the caller fails the check on either)."""
    state = {"applied": 0, "error": None}
    origin = "/".join(url.split("/", 3)[:3])
    rx = re.compile(r"/users/" + re.escape(player) + r"/(\d{4}-\d{2})\.json\.gz(\?.*)?$")

    def answer(route):
        if route.request.method == "HEAD":  # the site asks for the ETag first; there is no body to patch
            return route.fallback()
        try:
            month = rx.search(route.request.url).group(1)
            if "relic_rolls" in cfg:   # whichever month holds the linked run
                coop = json.loads(gunzip_if_needed(
                    page.context.request.get(f"{origin}/users/{player}/_coop.json.gz").body()))
                real = route.fetch()
                patched = patch_rolls(json.loads(gunzip_if_needed(real.body())), linked_ts(coop, cfg["with"]),
                                      cfg["relic_rolls"])
                if patched is None:
                    return route.fallback()
                state["applied"] += 1
                return route.fulfill(status=real.status, content_type="application/json",
                                     body=json.dumps(patched).encode("utf-8"))
            summary = json.loads(gunzip_if_needed(page.context.request.get(f"{origin}/users/{player}.json.gz").body()))
            if month != newest_month(summary):
                return route.fallback()
            real = route.fetch()
            doc = json.loads(gunzip_if_needed(real.body()))
            body = json.dumps(patch_month(doc, cfg["mod"], cfg["which"])).encode("utf-8")
            state["applied"] += 1
            route.fulfill(status=real.status, content_type="application/json", body=body)
        except Exception as e:
            state["error"] = state["error"] or f"{type(e).__name__}: {str(e).splitlines()[0][:160] if str(e) else ''}"
            route.fallback()
    page.route(rx, answer)
    return state


def _run_check(page, chk: dict, url: str, label: str, baseline: bool, res: Result, player: str = DEFAULT_PLAYER,
               watch: DataWatch | None = None, first_try: bool = True) -> tuple[str, str] | None:
    """One load of one check, its verdict added to res. Returns the stalled download (DataWatch.stalled) instead,
    with nothing added, when a first try should be repeated."""
    folder = _stub_upload(page, chk["upload_stub"], url) if chk.get("upload_stub") else None
    patch = _patch_runs_route(page, url, player, chk["patch_runs"]) if chk.get("patch_runs") else None
    requests = _record_requests(page, url)
    charts = (ChartUpdates(page, url, MONTH_RX if chk.get("hold_months") else None)
              if any("chart_updates" in e for e in chk["expect"]) else None)
    hall = _stub_hall(page, chk["hall_stub"]) if "hall_stub" in chk else None
    demand = _stub_demand(page, chk["fight_demand_stub"]) if "fight_demand_stub" in chk else None
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_MS)
    except Exception as e:
        res.fail(f"{label}: {url}: page did not load ({str(e).splitlines()[0][:160]}): inconclusive, nothing was asserted", True)
        return
    try:
        page.locator(chk["ready_when"]).first.wait_for(state="visible", timeout=READY_TIMEOUT_MS)
    except Exception:
        stall = watch.stalled() if watch else None
        if stall and first_try:
            return stall
        res.fail(f"{label}: {url}: {chk['ready_when']} never became visible: the page never reached its loaded state, "
                 "so nothing was asserted" + (f" (second try: {stall[0]} {stall[1]})" if stall else ""), True)
        return
    if demand is not None and (not demand["served"] or demand["error"]):
        res.fail(f"{label}: {url}: fight_demand_stub: the page's catalog.json was not replaced"
                 + (f" ({demand['error']})" if demand["error"] else "") + ": inconclusive, nothing was asserted", True)
        return
    if patch is not None and (patch["applied"] < 1 or patch["error"]):
        res.fail(f"{label}: {url}: patch_runs could not patch its run (patched {patch['applied']}"
                 + (f", {patch['error']}" if patch["error"] else "") + "): inconclusive, nothing was asserted", True)
        return
    for s in chk.get("steps", []):
        try:
            if "click" in s:
                page.locator(s["click"]).first.click(timeout=EXPECT_TIMEOUT_MS)
            elif "tap" in s:
                target = page.locator(s["tap"]).first
                target.scroll_into_view_if_needed(timeout=EXPECT_TIMEOUT_MS)
                page.wait_for_timeout(150)  # a press right after a scroll counts as stopping it (js/tooltip.js)
                target.tap(timeout=EXPECT_TIMEOUT_MS)
            elif "swipe" in s:
                swipe(page, s["swipe"])
            elif "select" in s:
                page.locator(s["select"][0]).first.select_option(s["select"][1], timeout=EXPECT_TIMEOUT_MS)
            elif "pick_files" in s:
                page.locator(s["pick_files"]).first.set_input_files(folder, timeout=EXPECT_TIMEOUT_MS)
            elif "fill" in s:
                page.locator(s["fill"][0]).first.fill(s["fill"][1], timeout=EXPECT_TIMEOUT_MS)
            elif "scroll" in s:
                before, after = page.locator(s["scroll"][0]).first.evaluate(SCROLL_JS, s["scroll"][1], timeout=EXPECT_TIMEOUT_MS)
                if before == after:
                    raise RuntimeError(f"it did not move (scrollTop stayed {before})")
            else:
                page.locator(s["wait_for"]).first.wait_for(state="visible", timeout=EXPECT_TIMEOUT_MS)
        except Exception as e:
            res.fail(f"{label}: {url}: step {json.dumps(s)} failed ({str(e).splitlines()[0][:160]})"
                     + (": the baseline could not show anything" if baseline else ""), baseline)
            return
    if hall is not None and not hall["served"]:
        res.fail(f"{label}: {url}: hall_stub: the page never requested /users/_hall.json.gz: inconclusive, "
                 "nothing was asserted", True)
        return
    for e in chk["expect"]:
        target = (f"request {e['request']}" if "request" in e
                  else f"chart_updates {e['chart_updates']}" if "chart_updates" in e else e["selector"])
        try:
            ok, op, want, got = evaluate(page, e, requests=requests, player=player, charts=charts)
        except CountError as ex:
            res.fail(f"{label}: {url}: {target} {ex}", baseline or ex.inconclusive)
            continue
        except Exception as ex:
            res.fail(f"{label}: {url}: {target} could not be evaluated ({str(ex).splitlines()[0][:160]})")
            continue
        new = bool(e.get("new"))
        where = f"{label}: {url}: {target} {op} expected {want!r}, observed {got!r}"
        if baseline:
            if new and ok:
                res.fail(f"{where}: marked new but it already passes on the baseline, so it proves nothing")
            elif not new and not ok:
                res.fail(f"{where}: not marked new but it fails on the baseline (a broken guard, or it should be marked new)")
        elif not ok:
            res.fail(where)


# ---- CLI ----

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run intent-check specs against a running site.")
    ap.add_argument("specs", nargs="+")
    ap.add_argument("--url", required=True)
    ap.add_argument("--baseline", action="store_true", help="new expectations must fail, the rest pass")
    ap.add_argument("--shots", action="store_true", help="keep screenshots of passing checks too")
    ap.add_argument("--player", default=DEFAULT_PLAYER)
    ap.add_argument("--shots-dir", default=None)
    ap.add_argument("--gamma", action="store_true", help="send the gamma session cookie (url must be the gamma site)")
    a = ap.parse_args(argv)
    specs = []
    for f in a.specs:
        try:
            obj = json.loads(Path(f).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            print(f"intent: {f}: {e}", file=sys.stderr)
            return 2
        bad = validate_spec(obj, obj.get("branch") if isinstance(obj, dict) else None)
        if bad:
            print(f"intent: {f} is not a valid spec:\n  " + "\n  ".join(bad), file=sys.stderr)
            return 2
        specs.append(obj)
    try:
        res = run_spec(specs, a.url, cookie=gamma_cookie() if a.gamma else None,
                       shots_dir=a.shots_dir or (Path("output") / "intent" / "adhoc"), baseline=a.baseline,
                       player_default=a.player, keep_shots=a.shots)
    except IntentError as e:
        print(f"intent: {e}", file=sys.stderr)
        return 1
    for line in res.failures:
        print("FAIL " + line)
    print(f"intent: {res.passed}/{res.checks} check(s) {'passed' if res.ok else 'FAILED'}"
          + (" (INCONCLUSIVE)" if res.inconclusive else "") + (f"; retries: {res.retries}" if res.retries else "")
          + (f"; screenshots: {len(res.shots)}" if res.shots else ""))
    return 0 if res.ok else 1


if __name__ == "__main__":
    sys.exit(main())
