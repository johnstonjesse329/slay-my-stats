"""Which test passes of an earlier commit still hold for this one.

A changed data file drops every pass. Otherwise a pass is kept only when nothing the test file reaches changed: the whole import chain and every file named on the
way, which is stricter than the selection (tools/areas.py). A test that can open a file under a name built at run
time never keeps its pass, a changed file no test can be linked to drops every pass, and so does a change to how
tests run.
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import areas
import select_tests

DROP_ALL = ("tools/run_tests.py", "tools/carry.py", "test_baseline_failures.json") + areas.EVERY_TEST
SELECTORS = ("tools/areas.py",)   # it chooses tests and changes no result
LISTING = {"glob", "rglob", "iterdir", "walk", "listdir", "scandir", "import_module", "run_path", "spec_from_file_location", "missing_imports"}


def built_names(source: str) -> bool:
    """True when the source can reach a file whose name is not written in it: it lists or walks a folder, asks git
    for the file list, loads code by path, or joins a repo path with something that is not a fixed string."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return True

    def rooted(node) -> bool:
        return any(isinstance(n, ast.Name) and (n.id == "__file__" or re.fullmatch(r"[A-Z_]*(ROOT|REPO|TOOLS|SITE|JS|HERE)[A-Z_]*", n.id))
                   for n in ast.walk(node))

    def fixed(node) -> bool:
        return isinstance(node, ast.Constant)

    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            f = n.func
            name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
            if name in LISTING:
                return True
            if name == "joinpath" or name == "join" and isinstance(f, ast.Attribute) and getattr(f.value, "attr", "") == "path":
                if rooted(n) and not all(fixed(a) for a in n.args[1:]):
                    return True
        elif isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div) and rooted(n.left) and not fixed(n.right):
            return True
        elif isinstance(n, ast.Constant) and n.value in ("ls-files", "ls-tree"):
            return True
    return False


def keep(root: Path, passed: list[str], changed: list[str]) -> tuple[set, str]:
    """(the files of `passed` whose pass still holds at this checkout, why none does or "")."""
    for path in changed:
        if areas._match(path, DROP_ALL):
            return set(), f"{path} changes how every test runs"
    for path in changed:   # a helper can build a data file's name, so its readers cannot all be found
        if not path.endswith(".py") and not areas._match(path, areas.TEXT + areas.STYLES + areas.PAGE):
            return set(), f"{path} is data a test may read under a name built at run time"
    graph = select_tests.Graph(root, select_tests.py_files(root), changed)
    if graph.broken:
        return set(), f"{graph.broken[0]} cannot be read"
    tests = set(passed)
    affected: set = set()
    for path in changed:
        name = Path(path).name
        direct = {f for f, strings in graph.strings.items()
                  if any(s.split("/")[-1].split("\\")[-1] == name for s in strings)}
        if path.endswith(".py"):
            direct |= graph.users.get(Path(path).stem, set())
        if path in SELECTORS:
            affected |= direct | {path}
            continue
        reached = graph.dependents((direct - set(SELECTORS)) | {path})
        if areas._match(path, areas.PAGE):
            reached |= set(select_tests.select(root, [path], sorted(tests))[0])
        elif path.endswith(".py") and not (reached & tests or path in tests):
            if not Path(path).name.startswith("test_"):
                return set(), f"no test can be linked to {path}"
        affected |= reached
    guards = select_tests.ALWAYS + select_tests.GUARDS
    kept = {t for t in tests - affected
            if (root / t).is_file() and not (t in guards and areas.guard_needed(t, changed))
            and not built_names((root / t).read_text(encoding="utf-8", errors="replace"))}
    return kept, ""


def load(path: Path) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
