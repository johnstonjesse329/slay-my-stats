"""Collects the package's rules, says what each rule's figures depend on, and picks the rules a change
touches (check_published.py --changed)."""
import ast
import functools
import gzip
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

from number_checks import balances, coverage, game_data, leftovers, mod_log, page, page_partners, page_run, page_tables, run_file, site_files

MODULES = (run_file, balances, mod_log, site_files, leftovers, page, page_partners, page_run, page_tables, game_data, coverage)
# Where the repo's scripts put their imports on sys.path, besides the importing file's own folder.
IMPORT_DIRS = ("", "tools", "tools/power_curve", "infra/lambda/ingest")

PARSER_ENTRY = ("run.py", "infra/lambda/ingest/handler.py")
# What building a published record runs: the parser, the Lambda around it and all they import.
PARSER = ("run.py", "relic_rolls.py", "shop_prices_seed.py", "shop_balance.py", "infra/lambda/ingest/*.py",
          *(f"tools/{n}.py" for n in (
              "art_manifest", "build_card_versions", "build_known_ids", "build_measured_cards", "build_run_ids",
              "extract_game_ids", "game_builds",
              "game_data_resolver", "local_game_data", "pck_root", "run_db", "run_db_tel", "worktree_setup")),
          *(f"tools/power_curve/{n}.py" for n in (
              "approaches", "derive_telemetry", "fight_demand", "fight_hp", "fights_vs_setup", "gamma_curves",
              "kept", "power_curve", "predict_fights", "telemetry_report")),
          "tools/number_checks/__init__.py", "tools/number_checks/base.py")
GAME_DATA = ("badge_catalog.json", "card_data.json", "card_game_data.json", "card_variants.json",
             "card_versions.json", "data_provenance.json", "encounter_slots.json", "enchantments_data.json",
             "event_catalog.json", "potion_data.json", "power_data.json", "relic_data.json", "relic_prices.json",
             "shop_prices.json", "game_builds/*.json", "tools/game_builds_policy.json", "tools/retired_ids.json")
_PUBLISHED = (*PARSER, *GAME_DATA)
# The `needs` of the rules written in check_published.py itself.
NEEDS = {name: _PUBLISHED for name in (
    "completeness", "identity", "deck", "relics", "minutes", "gold_gained", "hp_entering", "choice_pick",
    "choice_gain", "potions_held", "relics_held", "fight_result", "boss_deaths", "cards_in_turn",
    "energy_in_turn", "block_in_turn", "energy_balance", "energy_gained", "log_coverage", "relics_obtained",
    "relics_afford", "relics_vote", "shop_replay", "shop_verdict", "site_totals", "floor_cards", "card_replay",
    "card_rows", "card_verdict", "shop_afford", "shop_bought", "shop_for_sale", "shop_potions", "shop_log", "card_source",
    "damage_owner", "peak_damage", "damage_leader", "copies_kept", "fight_missing")}
NEEDS["card_table"] = (*_PUBLISHED, "card_shop.json")
NEEDS["relic_rolls"] = (*_PUBLISHED, "tools/relic_rolls_replay.py")
NEEDS["answer_key"] = (*_PUBLISHED, "tools/answer_key.json")

# Rules that run this checkout's own page or game-data code, so they test a change whichever parser
# built the data. Every other rule reads stored records.
BRANCH_CODE = frozenset(("page_overview", "page_run", "page_tables", "page_partners", "page_ratings",
                         "game_values", "debuff_list"))
NOT_EXERCISED = "not exercised: rebuild first"
OUT_OF_TIME = "ran out of time"
# In the main checkout: what the ignored inputs held at the last finished daily data check.
HASHES = "local_data/daily_data_check/input_hashes.json"


def needs_of(rule):
    needs = rule.needs or NEEDS.get(rule.name, ())
    if "tools/number_checks/*.py" in needs:  # the package's game-data checks import this
        needs = tuple(dict.fromkeys((*needs, "tools/pck_root.py")))
    if set(needs) & set(PARSER_ENTRY):
        needs = tuple(dict.fromkeys((*needs, *PARSER)))
    return needs


def all_rules():
    return [replace(rule, needs=needs_of(rule)) for module in MODULES for rule in module.RULES]


# -- what a change touches -------------------------------------------------------

def matches(path, pattern):
    """Whether a repo path is one a `needs` entry names. `*` stays within one folder."""
    regex = re.escape(pattern).replace(r"\*\*", ".*").replace(r"\*", "[^/]*")
    return re.fullmatch(regex, path) is not None


def checks_changed(path):
    return path == "tools/check_published.py" or path.startswith("tools/number_checks/")


def irrelevant(path):
    """Docs, tests, images and intent checks: nothing published comes from them."""
    name = path.rsplit("/", 1)[-1]
    return (path.startswith(("docs/", "intent-checks/", "infra/tests/", "tools/test_data/"))
            or name.startswith("test_")
            or name.lower().endswith((".md", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".drawio")))


def with_relied(names, rules):
    """`names` and every rule they rely on, directly or through another."""
    relies = {r.name: r.relies for r in rules}
    chosen, todo = set(names), list(names)
    while todo:
        for name in relies.get(todo.pop(), ()):
            if name in relies and name not in chosen:
                chosen.add(name)
                todo.append(name)
    return chosen


def ignored_hashes(root, rules):
    """{repo path: hash} of every git-ignored file the rules list in `needs`."""
    root = Path(root)
    patterns = {p + "/*" if p.endswith("**") else p for r in rules for p in needs_of(r)}
    files = sorted({f.relative_to(root).as_posix() for p in patterns for f in root.glob(p) if f.is_file()})
    done = subprocess.run(["git", "-C", str(root), "check-ignore", "--stdin", "-z"], input="\0".join(files),
                          capture_output=True, encoding="utf-8",
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # the nightly has no console
    if done.returncode not in (0, 1):  # 1: none of them is ignored
        raise subprocess.CalledProcessError(done.returncode, "git check-ignore")
    return {name: hashlib.sha256((root / name).read_bytes()).hexdigest()
            for name in filter(None, done.stdout.split("\0"))}


def changed_ignored(root, rules, record):
    """The ignored inputs that differ from the hashes in `record`, or have none there: git cannot say."""
    try:
        before = json.loads(Path(record).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        before = {}
    now = ignored_hashes(root, rules)
    return {name for name in {*now, *before} if now.get(name) != before.get(name)}


def select(changed, rules):
    """(names of the rules to run, one line of why for each changed file that chose any)."""
    needs = {r.name: needs_of(r) for r in rules}
    chosen, why = set(), []
    for path in sorted(changed):
        if checks_changed(path):
            found, reason = set(needs), "the checks themselves changed: every rule"
        elif irrelevant(path):
            continue
        else:
            found = {name for name, listed in needs.items() if any(matches(path, p) for p in listed)}
            if found:
                # a rule that lists nothing cannot say a change is not its own
                found |= {name for name, listed in needs.items() if not listed}
                reason = f"{len(found)} rules list it"
            else:
                found, reason = set(needs), "no rule lists it: every rule"
        chosen |= found
        why.append(f"{path}: {reason}")
    return with_relied(chosen, rules), why


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                          encoding="utf-8").stdout


def changed_files(root, base):
    """Repo paths that differ from the merge base with `base`, uncommitted and new files included."""
    start = _git(root, "merge-base", base, "HEAD").strip()
    out = _git(root, "diff", "--name-only", "--no-renames", "-z", start)
    out += _git(root, "ls-files", "--others", "--exclude-standard", "-z")
    return sorted(set(filter(None, out.split("\0"))))


def parser_version(root):
    """PARSER_VERSION of this checkout, read without importing the parser."""
    for name in ("infra/lambda/ingest/handler.py", "run.py"):
        path = Path(root) / name
        if not path.is_file():
            continue
        for node in ast.parse(path.read_text(encoding="utf-8-sig")).body:
            if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
                    and any(getattr(t, "id", None) == "PARSER_VERSION" for t in node.targets)):
                return node.value.value
    raise SystemExit("PARSER_VERSION is in neither handler.py nor run.py")


def stale_profiles(data, version):
    """(profiles not built by parser `version`, profiles)."""
    stale = total = 0
    for path in sorted((Path(data) / "users").glob("*.json.gz")):
        if path.name.startswith("_"):
            continue
        with gzip.open(path, "rt", encoding="utf-8") as f:
            total += 1
            stale += json.load(f).get("parser") != version
    return stale, total


def select_changed(data, root, base, rules, record=None):
    """(rules to run, rules the data cannot exercise), with the choice and why printed. With `record`,
    an ignored input that differs from it counts as changed too."""
    changed = set(changed_files(root, base))
    if record is not None:
        changed |= changed_ignored(root, rules, record)
    chosen, why = select(changed, rules)
    print(f"changed since the merge base with {base}:")
    print("\n".join(f"  {line}" for line in why) or "  nothing a rule depends on")
    stored, skipped = chosen - BRANCH_CODE, set()
    if stored:
        version = parser_version(root)
        stale, total = stale_profiles(data, version)
        if stale or not total:
            skipped = stored
    run = chosen - skipped
    print(f"rules to run ({len(run)}): {', '.join(sorted(run)) or 'none'}")
    if skipped:
        print(f"{NOT_EXERCISED}: {stale} of {total} profiles were not built by parser {version}, so these "
              f"prove nothing about this checkout: {', '.join(sorted(skipped))}")
    return run, skipped


# -- the time budget -------------------------------------------------------------

def without_budget(argv):
    out, skip = [], False
    for arg in argv:
        if not skip and arg != "--budget" and not arg.startswith("--budget="):
            out.append(arg)
        skip = arg == "--budget"
    return out


def run_within(seconds, argv):
    """The exit code of `python argv`, or 1 when it takes longer than `seconds`. The process it starts is
    ended with its own workers."""
    windows = os.name == "nt"
    child = subprocess.Popen([sys.executable, *without_budget(argv), "--budget=0"], start_new_session=not windows)
    try:
        return child.wait(seconds)
    except subprocess.TimeoutExpired:
        if windows:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(child.pid)], capture_output=True)
        else:
            os.killpg(child.pid, signal.SIGKILL)
        child.wait()
        print(f"FAILED, {OUT_OF_TIME}: over the budget of {seconds:g} seconds")
        return 1


# -- what `needs` leaves out ------------------------------------------------------

def _files(base, dotted):
    """The files importing `dotted` from the folder base runs: its packages, then the module."""
    out = []
    for part in dotted.split("."):
        base = base / part
        if (base / "__init__.py").is_file():
            out.append(base / "__init__.py")
        elif base.with_suffix(".py").is_file():
            return out + [base.with_suffix(".py")]
        elif not base.is_dir():
            break
    return out


@functools.lru_cache(maxsize=None)
def _imports(path, root):
    """The repo files one Python file imports, parsed once however many rules list it."""
    out = []
    dirs = [path.parent] + [root / d for d in IMPORT_DIRS]
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
        if isinstance(node, ast.Import):
            names, bases = [a.name for a in node.names], dirs
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            names = [".".join(filter(None, (module, a.name))) for a in node.names]
            bases = [path.parents[node.level - 1]] if node.level else dirs
        else:
            continue
        for name in names:
            out += next(filter(None, (_files(base, name) for base in bases)), [])
    return tuple(out)


def missing_imports(rule, root):
    """Repo modules the listed Python files import, directly or through others, that `needs` does not cover."""
    root = Path(root).resolve()
    listed = {p for pattern in rule.needs for p in root.glob(pattern) if p.is_file()}
    seen, todo = set(listed), [p for p in listed if p.suffix == ".py"]
    while todo:
        for found in _imports(todo.pop(), root):
            if found not in seen:
                seen.add(found)
                todo.append(found)
    return sorted(p.relative_to(root).as_posix() for p in seen - listed)
