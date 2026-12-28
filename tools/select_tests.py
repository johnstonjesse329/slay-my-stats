"""Which test files a change needs (tools/run_tests.py --changed). Stdlib only.

Anything the selector cannot classify selects the whole suite. What it can classify:

- A .py file in tools/, infra/lambda/, infra/slay_my_stats/, infra/app.py or build_site.py: every test that
  reaches it through imports or through a string naming it (load by path, subprocess, import_module),
  transitively, plus any test whose source names the file.
- A change to web files alone (WEB): a test is picked only if it can see them. Its own source names the file or
  one of its folders, or it uses page rendering (page_names: build_site, and every name in run.py/build_site.py
  that reaches a web file). Importing run.py to parse runs is not enough. Not site/pages/: the CDK stack lists
  those, so a change there is treated like any other ASSETS change.
- A web, doc or image file (see ASSETS) in any other change: no transitive walk. The .py files with a string naming the file or one
  of its folders (build_site.py globbing js/), the tests that import or load one of those directly, and any
  test whose source names the file. Most of the repo imports run.py or build_site.py for parsing alone.
- A .py file a conftest.py reaches, or an ASSETS file whose naming modules a conftest.py reaches: the whole suite.
- RUNNER_DATA (the runner's recorded timings and known failures): the runner's own tests.
- ALWAYS: tests that scan the tree, so any file can change their result. Added to every selection, except
  that a change to web files alone (WEB) leaves out NOT_WEB, the ones that read no web file.

Comments and docstrings are not dependencies. Ignored local files (game data) never show in the diff.
"""
from __future__ import annotations

import ast
import fnmatch
import re
import subprocess
from pathlib import Path

ALWAYS = (
    "infra/tests/test_check_styles.py",         # check_styles over every stylesheet and writer
    "infra/tests/test_deploy.py",               # git ls-files: every UI file is in a ui_checks list
    "infra/tests/test_dread_icon_labels.py",    # every js/*.js
    "infra/tests/test_no_syntax_warnings.py",   # every ingest source
    "infra/tests/test_s3_reads_guard.py",       # every tools/**/*.py
    "infra/tests/test_secrets_not_in_lambda_env.py",  # secrets guard over the synthesized stacks
    "infra/tests/test_sticky_z_index.py",       # every stylesheet
    "tools/power_curve/test_derive_telemetry.py",     # every .py file: derive() callers
    "tools/test_check_beta_not_filtering.py",   # the beta guard over the repo
    "tools/test_command_contract.py",           # copies every tracked file
    "tools/test_local_game_data.py",            # collects the whole power_curve folder
    "tools/test_no_detached_process.py",        # every tools/*.py
    "tools/test_versioned_game_data.py",        # every tools/**/*.py
)
WEB = ("js/*.js", "site/*", "dashboard.css")
# ALWAYS entries whose result a css, js or site file cannot change.
NOT_WEB = {
    "infra/tests/test_no_syntax_warnings.py": "compiles infra/lambda/ingest/*.py only",
    "infra/tests/test_s3_reads_guard.py": "reads tools/**/*.py only",
    "infra/tests/test_secrets_not_in_lambda_env.py": "checks Lambda environments; no web file feeds them",
    "tools/power_curve/test_derive_telemetry.py": "scans .py files; the rest is telemetry logs",
    "tools/test_command_contract.py": "runs --help of tools that read no web file to print it",
    "tools/test_local_game_data.py": "game data presence and power_curve test collection",
    "tools/test_no_detached_process.py": "reads tools/*.py only",
    "tools/test_versioned_game_data.py": "game data fixtures and tools/**/*.py",
}
PAGE_SOURCES = ("run.py", "build_site.py")
_WEB_STRING = re.compile(r"(js|site)(/.*)?|(.*/)?[\w*-]+\.js|(.*/)?dashboard\.css")
# Scanning calls that only reach test fixtures or a temp folder (tools/test_select_tests.py).
NOT_TREE_SCAN = {
    "infra/tests/test_ingest.py": "globs its help-log fixtures and temp run folders",
    "infra/tests/test_measured.py": "globs its log fixtures",
    "tools/test_run_db.py": "globs its help-log fixtures",
    "infra/tests/test_s3_cache.py": "globs its temp folder",
    "tools/test_game_builds.py": "lists temp folders",
    "tools/test_release_run.py": "globs the git folder's pass files and temp throwaway repos",
}

# Full suite even though some could be traced: everything depends on them, or they decide what runs.
FULL = ("run.py", "tools/run_tests.py", "tools/run_lock.py", "tools/select_tests.py", "tools/local_game_data.py",
        "conftest.py", "*/conftest.py", "*requirements*", "infra/tests/fixtures/*")
# Only the runner reads these.
RUNNER_DATA = ("tools/test_timings.json", "tools/test_baseline_failures.json")
RUNNER_TEST = "tools/test_run_tests.py"
MODULES = ("tools/*.py", "infra/lambda/*.py", "infra/slay_my_stats/*.py", "infra/tests/test_*.py",
           "infra/app.py", "build_site.py")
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


def select(root: Path, changed, tests: list[str]) -> tuple[dict, str]:
    """(test file -> why, "") for a partial run, or (every test -> why, reason) for the full suite.
    `changed` None means the diff could not be read."""
    def full(reason):
        return {t: "full suite" for t in tests}, reason

    if changed is None:
        return full("the diff against the base could not be read")
    for path in changed:
        if _match(path, FULL):
            return full(f"{path} changes what every test sees")
        if not (path.endswith(".py") and _match(path, MODULES)) and not _match(path, ASSETS + RUNNER_DATA):
            return full(f"{path} cannot be classified")
    graph = Graph(root, py_files(root), changed)
    if graph.broken:
        return full(f"{graph.broken[0]} does not parse")
    web_only = bool(changed) and all(_match(p, WEB) for p in changed)
    by_sight = web_only and not any(p.startswith("site/pages/") for p in changed)
    picked = {t: "always (scans the tree)" for t in ALWAYS if t in tests and not (web_only and t in NOT_WEB)}
    renders = re.compile(r"\b(%s)\b" % "|".join(sorted(page_names(root)))) if by_sight else None
    for path in changed:
        name = Path(path).name
        if path in RUNNER_DATA:
            if RUNNER_TEST in tests and picked.get(RUNNER_TEST, "always").startswith("always"):
                picked[RUNNER_TEST] = f"reads {path}"
            continue
        if _match(path, ASSETS):
            words = {name, *Path(path).parts[:-1]}
            seeds = {f for f, ss in graph.strings.items()
                     if any(s in words or name in s or words & set(s.split("/")) for s in ss)}
            reached = seeds.union(*(graph.users.get(Path(f).stem, ()) for f in seeds))   # one hop
            through = graph.dependents(seeds)      # a conftest still counts however far it is
        else:
            stem = Path(path).stem
            if stem == "__init__":
                return full(f"{path} is a package file")
            reached = through = graph.dependents({path})
        conftest = next((f for f in sorted(through) if _match(f, ("conftest.py", "*/conftest.py"))), None)
        if conftest:
            return full(f"{path} is used by {conftest}")
        for t in tests:
            if t == path:
                why = "changed"
            elif by_sight:
                text = graph.text.get(t, "")
                if name in text:
                    why = f"names {name}"
                elif any(words & set(s.split("/")) - {name} for s in graph.strings.get(t, ())):
                    why = f"names a folder of {path}"
                elif renders.search(text):
                    why = "uses page rendering"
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
    return picked, ""
