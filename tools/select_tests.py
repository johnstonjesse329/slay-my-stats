"""Which test files a change needs (tools/run_tests.py --changed). Stdlib only.

Anything the selector cannot classify selects the whole suite, TOOL_TESTS included.

TOOL_TESTS test our own workflow tools. When no changed file is in WORKFLOW they are dropped from the selection, even
if something else (docs, web files, the Lambda handler, a run.py change that is otherwise the full suite) picked them;
a test file that itself changed always runs. They are never dropped when the diff can't be read, a file matches FULL
or can't be classified, run.py's base can't be read, a source doesn't parse or a conftest is involved.

What it can classify:

- A .py file in tools/, infra/lambda/, infra/slay_my_stats/, infra/app.py or build_site.py: every test that
  reaches it through imports or through a string naming it (load by path, subprocess, import_module),
  transitively, plus any test whose source names the file.
- A web file (WEB), whatever else changed with it: a test is picked only if it can see it. Its own source names the
  file or one of its folders, it imports or loads a module with a string naming the file (one hop), or it uses page
  rendering (page_names: build_site, and every name in run.py/build_site.py
  that reaches a web file). Importing run.py to parse runs is not enough. Not site/pages/: the CDK stack lists
  those, so a change there is picked like a doc or image.
- A .mjs file in tools/ (SCRIPTS: a helper a hand-run browser tool starts): picked like the .py files with a
  string naming it.
- A doc, image, intent check or site/pages/ file (the rest of ASSETS): no transitive walk. The .py files with a string
  naming the file or one of its folders (build_site.py globbing js/), the tests that import or load one of those
  directly, and any test whose source names the file. Most of the repo imports run.py or build_site.py for parsing
  alone.
- A .py file a conftest.py reaches, or an ASSETS file whose naming modules a conftest.py reaches: the whole suite.
- RUNNER_DATA (the runner's recorded timings and known failures): the runner's own tests.
- INSTALLERS (the .ps1 files listed there, each a workflow tool): the tests listed for it and any test whose source
  names it. A .ps1 that is not listed cannot be classified.
- RUNNER (the runner, its lock and this selector): RUNNER_TESTS plus every test that imports or names one of them.
- run.py: a "page edit" is picked like a web change; any other edit, or any doubt, is the whole suite. It is a page
  edit only if the base and working-tree versions both parse, have the same top-level statements in the same order,
  and every changed statement is a page-only function with the same signature and decorators. Page-only: one of SEEDS
  or a helper of theirs that only page-only functions and main() reference in run.py, that no non-test .py file but
  build_site.py references, and that nothing looks up indirectly; both versions must agree. A page edit selects tests
  that use page rendering or a changed function (or something in run.py/build_site.py that reaches it), tests that
  read run.py as text.
- ALWAYS: tests that scan the tree, so any file can change their result. Added to every selection. One is left out
  only if every changed file allows it: a web file or an intent check allows NOT_WEB, a page edit of run.py allows
  NOT_PAGE, anything else allows nothing.

Comments and docstrings are not dependencies. Ignored local files (game data) never show in the diff.
"""
from __future__ import annotations

import ast
import fnmatch
import re
import subprocess
from pathlib import Path

ALWAYS = (
    "tools/test_check_domains.py",              # git ls-files: every tracked file has a check domain
    "infra/tests/test_check_styles.py",         # check_styles over every stylesheet and writer
    "infra/tests/test_cost_explorer_guard.py",   # every tools/*.py: no unasked Cost Explorer call
    "infra/tests/test_deploy.py",               # git ls-files: every UI file is in a ui_checks list
    "infra/tests/test_dread_icon_labels.py",    # every js/*.js
    "infra/tests/test_modded.py",               # run.py, infra/lambda and tools: callers of the run filters
    "infra/tests/test_in_site_links.py",        # run.py, build_site.py, js and site: no new-tab link
    "infra/tests/test_month_fetch_options.py",  # every js/*.js and site/*.js
    "infra/tests/test_no_syntax_warnings.py",   # every ingest source
    "infra/tests/test_s3_reads_guard.py",       # every tools/**/*.py
    "infra/tests/test_secrets_not_in_lambda_env.py",  # secrets guard over the synthesized stacks
    "infra/tests/test_spirenet.py",             # every infra test that runs the digest stubs spirenet
    "infra/tests/test_sticky_z_index.py",       # every stylesheet
    "tools/power_curve/test_derive_telemetry.py",     # every .py file: derive() callers
    "tools/test_check_beta_not_filtering.py",   # the beta guard over the repo
    "tools/test_command_contract.py",           # copies every tracked file
    "tools/test_local_game_data.py",            # collects the whole power_curve folder
    "tools/test_no_detached_process.py",        # every tools/*.py
    "tools/test_number_checks_base.py",         # imports of every tools/number_checks/*.py
    "tools/test_versioned_game_data.py",        # every tools/**/*.py
)
# Tests of the hand-kept lists about tools/. Any change to a tool picks them, and `release.py ready` runs them
# (tools/export_check.py).
GUARDS = ("tools/test_select_tests.py",)
WEB = ("js/*.js", "site/*", "dashboard.css")
# The page number rules run this page code; their tests reach it by glob, several imports deep.
PAGE_CODE = ("js/*.js", "site/boot.js")
PAGE_CODE_TESTS = "tools/test_number_checks_page*.py"
INTENT_CHECKS = "intent-checks/*.json"
# Each PowerShell script the selector knows -> the tests of what it registers.
INSTALLERS = {
    "tools/install_build_watch.ps1": ("infra/tests/test_build_watch.py", "tools/test_select_tests.py"),
    "tools/install_daily_tests.ps1": ("tools/test_daily_tests.py", "tools/test_select_tests.py"),
    "tools/install_daily_data_check.ps1": ("tools/test_daily_data_check.py", "tools/test_select_tests.py"),
}
# ALWAYS entries whose result a css, js or site file, or an intent check, cannot change.
NOT_WEB = {
    "infra/tests/test_modded.py": "reads run.py and .py files; its tables are made up",
    "infra/tests/test_no_syntax_warnings.py": "compiles infra/lambda/ingest/*.py only",
    "infra/tests/test_s3_reads_guard.py": "reads tools/**/*.py only",
    "infra/tests/test_secrets_not_in_lambda_env.py": "checks Lambda environments; no web file feeds them",
    "tools/power_curve/test_derive_telemetry.py": "scans .py files; the rest is telemetry logs",
    "tools/test_command_contract.py": "runs --help of tools that read no web file to print it",
    "tools/test_local_game_data.py": "game data presence and power_curve test collection",
    "tools/test_no_detached_process.py": "reads tools/*.py only",
    "tools/test_number_checks_base.py": "made-up rules and tools/number_checks/*.py; reads no web file",
    "tools/test_versioned_game_data.py": "game data fixtures and tools/**/*.py",
}
# ALWAYS entries whose result a page edit in run.py cannot change. derive() callers are any .py file, run.py included.
NOT_PAGE = set(NOT_WEB) - {"tools/power_curve/test_derive_telemetry.py", "infra/tests/test_modded.py"}
PAGE_SOURCES = ("run.py", "build_site.py")
SEEDS = ("dashboard_body_html", "build_html")
# run.py read as source: by name in a string, or through the module.
_READS_RUN = re.compile(r"getsource|\brun\.__file__")
_NAMES_RUN = re.compile(r"(?<![\w-])run\.py\b")
_WEB_STRING = re.compile(r"(js|site)(/.*)?|(.*/)?[\w*-]+\.js|(.*/)?dashboard\.css")
# Scanning calls that only reach test fixtures or a temp folder (tools/test_select_tests.py).
NOT_TREE_SCAN = {
    "infra/tests/test_ingest.py": "globs its help-log fixtures and temp run folders",
    "infra/tests/test_measured.py": "globs its log fixtures",
    "tools/test_run_db.py": "globs its help-log fixtures",
    "infra/tests/test_s3_cache.py": "globs its temp folder",
    "tools/test_game_builds.py": "lists temp folders",
    "tools/test_derive_card_shop.py": "globs the untracked game_builds snapshots",
    "tools/test_release_run.py": "globs the git folder's pass files and temp throwaway repos",
    "tools/test_run_tests.py": "globs its temp folders",
}

# Full suite even though some could be traced: everything depends on them, or they decide what runs.
FULL = ("tools/local_game_data.py",
        "conftest.py", "*/conftest.py", "*requirements*", "infra/tests/fixtures/*")
# Only the runner reads these.
RUNNER_DATA = ("tools/test_timings.json", "tools/test_baseline_failures.json")
RUNNER_TEST = "tools/test_run_tests.py"
RUNNER = ("tools/run_tests.py", "tools/run_lock.py", "tools/select_tests.py")
RUNNER_TESTS = (RUNNER_TEST, "tools/test_run_lock.py", "tools/test_select_tests.py")
# Tests of our own workflow tools. Not here, so selected like any other test: test_feedback_batch (production feedback
# data), test_intent_check (session cookie handling).
# A check of a repo file that is not in WORKFLOW (the CDK stack, run.py, the handler) goes in a test outside this list,
# such as tools/test_release_inputs.py, or a change to that file alone would not run it.
TOOL_TESTS = (
    "infra/tests/test_auto_queue.py",
    "infra/tests/test_ship.py",
    "tools/test_check_pushed_history.py",
    "tools/test_install_shared_hooks.py",
    "tools/test_post_checkout.py",
    "tools/test_progress.py",
    "tools/test_release.py",
    "tools/test_release_run.py",
    "tools/test_run_lock.py",
    "tools/test_run_tests.py",
    "tools/test_spend_check.py",
    "tools/test_whats_at.py",
    "tools/test_work_status.py",
    "tools/test_areas.py",
    "tools/test_worktree_remove.py",
)
# What TOOL_TESTS test. tools/test_select_tests.py fails when one of them reaches a tool that is neither here nor in
# its list of exceptions. A change to run.py or the Lambda handler alone can still break a workflow tool that loads
# it. That is accepted: the daily run of every test (tools/daily_tests.py) catches it.
WORKFLOW = (
    *("tools/%s.py" % n for n in (   # one name a line, sorted: separate additions then merge by themselves
        "auto_queue",
        "auto_snapshot",
        "blob_cache",
        "build_run_ids",
        "build_showcase",
        "build_watch",
        "check_domains",
        "check_owner_quotes",
        "check_published",
        "check_pushed_history",
        "claude_push_guard",
        "concoct_fingerprint",
        "cpu_affinity",
        "daily_data_check",
        "areas",
        "daily_tests",
        "data_only_snapshot",
        "deploy",
        "detach",
        "diff_game_data",
        "export_check",
        "extract_game_ids",
        "game_builds",
        "game_data_resolver",
        "install_shared_hooks",
        "intent_check",
        "number_check",
        "pck_root",
        "prod_check",
        "progress",
        "rebuild_profiles",
        "rebuild_scope",
        "refresh_fight_demand",
        "refresh_game_data",
        "release",
        "release_data_check",
        "release_run",
        "relic_rolls_replay",
        "run_lock",
        "run_tests",
        "s3_cache",
        "select_tests",
        "shared_dir_store",
        "ship",
        "spend_check",
        "ui_checks",
        "ui_closure",
        "upload_check",
        "whats_at",
        "work_status",
        "worktree_remove",
        "worktree_setup",
    )),
    *RUNNER_DATA,
    *INSTALLERS,
    "infra/tests/test_auto_queue.py", "infra/tests/test_auto_snapshot.py",   # the second: imported by the first
    "infra/tests/test_ship.py", "tools/test_check_pushed_history.py", "tools/test_install_shared_hooks.py",
    "tools/test_release.py", "tools/test_release_run.py", "tools/test_run_tests.py",
    "tools/test_spend_check.py",
    "tools/test_worktree_remove.py", "tools/test_progress.py", "tools/test_work_status.py",
)
MODULES = ("tools/*.py", "infra/lambda/*.py", "infra/slay_my_stats/*.py", "infra/tests/test_*.py",
           "infra/app.py", "build_site.py")
SCRIPTS = ("tools/*.mjs",)
ASSETS = ("js/*.js", "site/*", "dashboard.css", "docs/*", "images/*", "intent-checks/*", "README.md")


def _match(path: str, patterns) -> bool:
    return any(fnmatch.fnmatchcase(path, p) for p in patterns)


def py_files(root: Path) -> list[str]:
    """Tracked and new (not ignored) .py files."""
    out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "*.py"],
                         cwd=root, capture_output=True, check=True).stdout.decode("utf-8", "replace")
    return sorted({p for p in out.split("\0") if p and (root / p).is_file()})


def scan(source: str) -> tuple[set, set]:
    """(imported names, string constants outside docstrings) of one source file."""
    tree = ast.parse(source)
    docs = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
    imports, strings = set(), set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            imports.update(part for a in n.names for part in a.name.split("."))
        elif isinstance(n, ast.ImportFrom):
            imports.update((n.module or "").split("."))
            imports.update(a.name for a in n.names)
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
            strings.add(n.value)
    return imports, strings


def page_names(root: Path) -> set[str]:
    """build_site, plus each top-level function or constant of PAGE_SOURCES that reaches a web file, directly or
    through another one. "main" is left out: too many files have one."""
    names = {"build_site"}
    for source in PAGE_SOURCES:
        if not (root / source).is_file():
            continue
        defs = {}
        for n in ast.parse((root / source).read_text(encoding="utf-8", errors="replace")).body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                defs[n.name] = n
            elif isinstance(n, (ast.Assign, ast.AnnAssign)):
                for t in n.targets if isinstance(n, ast.Assign) else [n.target]:
                    if isinstance(t, ast.Name):
                        defs[t.id] = n
        found = {k for k, n in defs.items() if any(
            isinstance(c, ast.Constant) and isinstance(c.value, str) and _WEB_STRING.fullmatch(c.value)
            for c in ast.walk(n))}
        used = {k: {x.id for x in ast.walk(n) if isinstance(x, ast.Name)} for k, n in defs.items()}
        while more := {k for k in defs if k not in found and used[k] & found}:
            found |= more
        names |= found - {"main"}
    return names


class Graph:
    def __init__(self, root: Path, files: list[str], changed: list[str]):
        self.text, self.strings, refs, self.broken = {}, {}, {}, []
        stems = {Path(p).stem for p in [*files, *changed] if p.endswith(".py")} - {"__init__"}
        for f in files:
            self.text[f] = (root / f).read_text(encoding="utf-8", errors="replace")
            try:
                imports, self.strings[f] = scan(self.text[f])
            except (SyntaxError, ValueError):
                self.broken.append(f)
                continue
            # A string is a dependency when it is a path or module name, not prose that mentions a file.
            # A bare stem counts only in a file that builds module names (".py", import_module).
            builds = ".py" in self.strings[f] or "import_module" in self.text[f]
            named = set(imports)
            for s in self.strings[f]:
                if re.fullmatch(r"[\w./\\{}*-]*\w\.py", s):
                    named.add(re.split(r"[/\\]", s)[-1][:-3])
                elif re.fullmatch(r"\w+(\.\w+)+", s):         # "tools.x" for import_module or -m
                    named.update(s.split("."))
                elif builds:
                    named.add(s)
            # Naming a test file runs or lists it; only an import makes another file depend on its content
            # (a test whose own source names it is still picked in select).
            named -= {s for s in named - imports if s.startswith("test_")}
            refs[f] = named & stems
        self.users: dict = {}      # stem -> files that import or name it
        for f, names in refs.items():
            for s in names:
                self.users.setdefault(s, set()).add(f)

    def dependents(self, seeds) -> set:
        seen, todo = set(seeds), list(seeds)
        while todo:
            for f in self.users.get(Path(todo.pop()).stem, ()):
                if f not in seen:
                    seen.add(f)
                    todo.append(f)
        return seen


def base_text(root: Path, base: str | None, path: str) -> str | None:
    """`path` as it is in commit `base`, or None if that cannot be read."""
    if not base:
        return None
    r = subprocess.run(["git", "show", "--end-of-options", f"{base}:{path}"], cwd=root, capture_output=True,
                       stdin=subprocess.DEVNULL)
    if r.returncode:
        return None
    return r.stdout.decode("utf-8", "replace").replace("\r\n", "\n")


def _refs(node) -> set:
    """Every name a piece of code mentions: variables, attributes, imports and strings outside docstrings."""
    docs = {id(n.value) for n in ast.walk(node) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
    out = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Name):
            out.add(n.id)
        elif isinstance(n, ast.Attribute):
            out.add(n.attr)
        elif isinstance(n, ast.alias):
            out.update(n.name.split("."))
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
            out.add(n.value)
    return out


def _looks_up_by_name(tree, aliases: set | None = None) -> bool:
    """Code that can reach a function of run.py without spelling its name. `aliases` are the names another file
    binds run.py to; None means `tree` is part of run.py itself."""
    for n in ast.walk(tree):
        if isinstance(n, ast.Subscript) and ast.unparse(n) in (
                "sys.modules[__name__]" if aliases is None else "sys.modules['run']",):
            return True
        if aliases is None:
            if isinstance(n, ast.Name) and n.id in ("globals", "locals", "eval", "exec"):
                return True
        elif isinstance(n, ast.Attribute) and n.attr == "__dict__" and ast.unparse(n.value) in aliases:
            return True
        elif (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("getattr", "vars")
                and n.args and ast.unparse(n.args[0]) in aliases
                and not (len(n.args) > 1 and isinstance(n.args[1], ast.Constant))):
            return True
    return False


def _statements(source: str) -> list:
    """(name or None, node, source text with decorators) for each top-level statement."""
    lines = source.split("\n")
    out = []
    for n in ast.parse(source).body:
        first = min([n.lineno, *(d.lineno for d in getattr(n, "decorator_list", ()))])
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names = [n.name]
        else:
            names = [x.id for x in ast.walk(n) if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store)]
        out.append((tuple(names), n, "\n".join(lines[first - 1:n.end_lineno])))
    return out


def _page_only(statements: list, outside: set) -> set:
    """The SEEDS and their helpers that nothing but page code and main() references."""
    funcs = {names[0]: n for names, n, _ in statements if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    refs = [(n.name if getattr(n, "name", None) in funcs else None, _refs(n)) for _, n, _ in statements]
    used = {name: r for name, r in refs if name}
    page, todo = set(), [s for s in SEEDS if s in funcs]
    while todo:
        name = todo.pop()
        if name not in page and name != "main":
            page.add(name)
            todo.extend(used[name] & set(funcs))
    page -= outside
    while True:
        bad = {p for p in page for owner, r in refs if p in r and owner != p and owner not in page | {"main"}}
        if not bad:
            return page
        page -= bad


def page_edit(root: Path, graph: "Graph", base: str | None) -> set | bool | None:
    """The changed function names if run.py's change since `base` is a page edit, False if it is not one, and None if
    that could not be checked (the base or the working copy cannot be read or parsed)."""
    old, new = base_text(root, base, "run.py"), graph.text.get("run.py")
    if old is None or new is None:
        return None
    try:
        before, after = _statements(old), _statements(new.replace("\r\n", "\n"))
    except (SyntaxError, ValueError):
        return None
    names = [s[0] for s in after]
    defined = [x for n in names for x in n]
    if [s[0] for s in before] != names or any(s not in defined for s in SEEDS):
        return False
    changed = set()
    for (_, a, a_text), (name, b, b_text) in zip(before, after):
        if a_text == b_text:
            continue
        if type(a) is not type(b) or not isinstance(b, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return False

        def head(f):
            return [ast.dump(x) for x in (f.args, *f.decorator_list, *([f.returns] if f.returns else []))]
        if head(a) != head(b) or defined.count(name[0]) != 1:
            return False
        changed.add(name[0])
    outside = set()
    for f, text in graph.text.items():
        if f in ("run.py", "tools/select_tests.py") or Path(f).name.startswith("test_"):   # SEEDS only names them
            continue
        if "run" not in text and not any(c in text for c in changed):
            continue
        tree = ast.parse(text)
        aliases = {a.asname or a.name for n in ast.walk(tree) if isinstance(n, ast.Import)
                   for a in n.names if a.name == "run"}
        if _looks_up_by_name(tree, aliases):
            return False
        if f != "build_site.py":
            outside |= _refs(tree) & changed
    for statements in (before, after):
        if any(_looks_up_by_name(n) for _, n, _ in statements):
            return False
        if not changed <= _page_only(statements, outside):
            return False
    return changed


def _through(root: Path, changed: set) -> set:
    """`changed` plus everything in PAGE_SOURCES that reaches one of them."""
    used = {}
    for source in PAGE_SOURCES:
        if (root / source).is_file():
            for names, n, _ in _statements((root / source).read_text(encoding="utf-8", errors="replace")):
                for name in names:
                    used.setdefault(name, set()).update(_refs(n))
    found = set(changed)
    while more := {k for k in used if k not in found and used[k] & found}:
        found |= more
    return found - {"main"}


def _reach(graph: "Graph", path: str) -> tuple[set, set]:
    """(files whose tests `path` picks, files to search for a conftest)."""
    name = Path(path).name
    if _match(path, SCRIPTS):
        reached = graph.dependents({f for f, ss in graph.strings.items() if any(s.split("/")[-1] == name for s in ss)})
        return reached, reached
    if not _match(path, ASSETS):
        reached = graph.dependents({path})
        return reached, reached
    words = {name, *Path(path).parts[:-1]}
    seeds = {f for f, ss in graph.strings.items()
             if any(s in words or name in s or words & set(s.split("/")) for s in ss)}
    reached = seeds.union(*(graph.users.get(Path(f).stem, ()) for f in seeds))   # one hop
    return reached, graph.dependents(seeds)      # a conftest still counts however far it is


def _naming_helpers(graph: "Graph", path: str) -> list[str]:
    """The non-test modules with a string naming the file `path`, or a .js glob that matches it: a test can read it through one. PAGE_SOURCES are
    left to the page rendering rule, and this selector names web files only to classify them."""
    name = Path(path).name
    return [f for f, strings in graph.strings.items()
            if not Path(f).name.startswith("test_") and f not in (*PAGE_SOURCES, "tools/select_tests.py")
            and any(s.split("/")[-1] == name or (s.endswith(".js") and "/" in s and "*" in s.split("/")[-1]
                                                  and fnmatch.fnmatchcase(path, s)) for s in strings)]


def _conftest(files) -> str | None:
    return next((f for f in sorted(files) if Path(f).name == "conftest.py"), None)


def select(root: Path, changed, tests: list[str], base: str | None = None) -> tuple[dict, str]:
    """(test file -> why, "") for a partial run, or (every test -> why, reason) for the full suite.
    `changed` None means the diff could not be read. `base` is the commit `changed` was taken against; without it
    a run.py change is the full suite."""
    def full(reason):
        return {t: "full suite" for t in tests}, reason

    def without_tools(picked):
        if any(p in WORKFLOW for p in changed):
            return picked
        return {t: why for t, why in picked.items() if t not in TOOL_TESTS or t in changed}

    if changed is None:
        return full("the diff against the base could not be read")
    for path in changed:
        if _match(path, FULL):
            return full(f"{path} changes what every test sees")
        if (not (path.endswith(".py") and _match(path, MODULES))
                and not _match(path, ASSETS + SCRIPTS + RUNNER_DATA + RUNNER + ("run.py",)) and path not in INSTALLERS):
            return full(f"{path} cannot be classified")
        if Path(path).stem == "__init__" and not _match(path, ASSETS):
            return full(f"{path} is a package file")
    graph = Graph(root, py_files(root), changed)
    if graph.broken:
        return full(f"{graph.broken[0]} does not parse")
    edited = None
    if "run.py" in changed:
        edited = page_edit(root, graph, base)
        if edited is None:
            return full("run.py changed, and its base or working copy could not be read")
        if edited is False:
            for path in changed:    # a conftest further down the list still counts
                conftest = _conftest(_reach(graph, path)[1])
                if conftest:
                    return full(f"{path} is used by {conftest}")
            picked, reason = full("run.py changed beyond its page functions")
            return without_tools(picked), reason
    others = [p for p in changed if p != "run.py" or edited is None]
    by_sight = {p for p in others if _match(p, WEB) and not p.startswith("site/pages/")}

    def allows(path):    # the ALWAYS entries this file cannot change
        if path == "run.py" and edited is not None:
            return NOT_PAGE
        return set(NOT_WEB) if _match(path, WEB + (INTENT_CHECKS,)) else set()
    skip = set.intersection(*(allows(p) for p in changed)) if changed else set()
    picked = {t: "always (scans the tree)" for t in ALWAYS if t in tests and t not in skip}
    if any(p.startswith("tools/") and p.count("/") == 1 and p.endswith(".py") for p in changed):
        picked.update((t, "checks the lists of tools") for t in GUARDS if t in tests)
    renders = None
    if by_sight or edited is not None:
        names = page_names(root) | (_through(root, edited) if edited is not None else set())
        renders = re.compile(r"\b(%s)\b|\brun\.main\b" % "|".join(sorted(names)))
    if by_sight:    # worked out once, however many web files changed
        renderers = {t for t in tests if renders.search(graph.text.get(t, ""))}
        folders = {t: {part for s in graph.strings.get(t, ()) for part in s.split("/")} for t in tests}
        helped = {}    # test -> (helper it imports or loads, web file the helper names)
        for path in sorted(by_sight):
            for helper in _naming_helpers(graph, path):
                for t in graph.users.get(Path(helper).stem, ()):
                    helped.setdefault((t, path), helper)
    if edited is not None:
        def reads(f):
            return bool(_READS_RUN.search(graph.text.get(f, ""))
                        or any(_NAMES_RUN.search(x) for x in graph.strings.get(f, ())))
        for f in graph.text:
            if Path(f).name == "conftest.py" and (renders.search(graph.text[f]) or reads(f)):
                return full(f"run.py's page is used by {f}")
        found = {}
        for t in tests:
            if renders.search(graph.text.get(t, "")):
                found[t] = "uses page rendering, and run.py's page changed"
            elif reads(t):
                found[t] = "reads run.py as text"
        for t in list(found):    # a test that imports one of those tests
            for f in graph.dependents({t}) - {t}:
                if f in tests:
                    found.setdefault(f, f"imports {t}")
        for t, why in found.items():
            if t not in picked or picked[t].startswith("always"):
                picked[t] = why
    for path in others:
        name = Path(path).name
        if path in RUNNER_DATA:
            if RUNNER_TEST in tests and picked.get(RUNNER_TEST, "always").startswith("always"):
                picked[RUNNER_TEST] = f"reads {path}"
            continue
        if path in INSTALLERS:
            for t in tests:
                if t in INSTALLERS[path] or name in graph.text.get(t, ""):
                    if t not in picked or picked[t].startswith("always"):
                        picked[t] = f"tests {name}"
            continue
        if path in RUNNER:
            stem = Path(path).stem
            conftest = _conftest(graph.dependents({path}))
            if conftest:
                return full(f"{path} is used by {conftest}")
            for t in tests:
                if t == path:
                    why = "changed"
                elif t in RUNNER_TESTS:
                    why = "a test of the test runner"
                elif t in graph.users.get(stem, ()) or name in graph.text.get(t, ""):
                    why = f"imports or names {name}"
                else:
                    continue
                if t not in picked or picked[t].startswith("always"):
                    picked[t] = why
            continue
        words = {name, *Path(path).parts[:-1]}
        reached, through = _reach(graph, path)
        conftest = _conftest(through)
        if conftest:
            return full(f"{path} is used by {conftest}")
        for t in tests:
            if t == path:
                why = "changed"
            elif path in by_sight:
                if name in graph.text.get(t, ""):
                    why = f"names {name}"
                elif folders[t] & (words - {name}):
                    why = f"names a folder of {path}"
                elif t in renderers:
                    why = "uses page rendering"
                elif (t, path) in helped:
                    why = f"reaches {helped[t, path]}, which names {name}"
                else:
                    continue
            elif t in reached:
                why = f"reaches {path}"
            elif name in graph.text.get(t, ""):
                why = f"names {name}"
            else:
                continue
            if t not in picked or picked[t].startswith("always"):
                picked[t] = why
        if _match(path, PAGE_CODE):
            for t in tests:
                if _match(t, (PAGE_CODE_TESTS,)) and picked.get(t, "always").startswith("always"):
                    picked[t] = f"page number rules run {name}"
    return without_tools(picked), ""
