"""
tools/ui_closure.py -- the .py files of a commit that what builds and runs the browser checks can load.

tools/deploy.py keys a browser job's recorded pass on committed files, and a .py file outside this set cannot
change what a job finds. The set is followed forwards from ROOTS by imports and by strings that name a .py file or
module (tools/select_tests.py's Graph reads both), in the commit's own sources. Test files are never followed or
counted. A file that does not parse, or a module or script loaded by a name the source does not spell out,
raises: there is then no key, and the checks run.
"""
import ast
import subprocess
from pathlib import Path

import select_tests

ROOTS = ("build_site.py", "run.py", "tools/serve_site.py", "tools/ui_checks.py", "tools/deploy.py")
# Imports and names that are followed by nothing a build or a check does, so they are not edges here.
SELF = "tools/ui_closure.py"
DROPPED = {
    # "build_watch" in deploy.py is the folder under local_data that sealed_builds() reads, not the script.
    ("tools/deploy.py", "tools/build_watch.py"),
    # deploy.py takes ship.py's usage text for a refusal message. ship.py orchestrates releases (release.py,
    # export_check.py, and through them the test runner); none of it runs inside a build or a check.
    ("tools/deploy.py", "tools/ship.py"),
    # This module reads sources with select_tests to work out the key; no build or check does.
    ("tools/ui_closure.py", "tools/select_tests.py"),
}


def is_test(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return name.startswith("test_") or name == "conftest.py" or path.startswith("infra/tests/")


class _Sources:
    """The commit's sources in the shape Graph reads them: (root / name).read_text()."""

    def __init__(self, texts):
        self.texts = texts

    def __truediv__(self, name):
        text = self.texts[name]

        class _File:
            def read_text(self, **kw):
                return text

        return _File()


def read_blobs(repo: Path, files: dict) -> dict:
    """{path: source} of {path: "mode type blob"}, from one git call."""
    if not files:
        return {}
    ids = "".join(what.split()[2] + "\n" for what in files.values()).encode()
    out = subprocess.run(["git", "cat-file", "--batch"], cwd=repo, input=ids, capture_output=True, check=True).stdout
    texts, at = {}, 0
    for path in files:
        end = out.index(b"\n", at)
        size = int(out[at:end].split()[2])
        texts[path] = out[end + 1:end + 1 + size].decode("utf-8-sig", "replace")
        at = end + size + 2
    return texts


def unresolved_loads(source: str) -> list:
    """Lines that load a module or script by a name the source does not spell out."""
    def spelled(node, seen=()):
        for n in ast.walk(node):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.endswith(".py"):
                return True
            if isinstance(n, ast.Name) and n.id not in seen:
                if any(spelled(v, (*seen, n.id)) for v in values.get(n.id, ())):
                    return True
        return False

    tree = ast.parse(source)
    values: dict = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name):
                    values.setdefault(t.id, []).append(n.value)
    lines = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        name = getattr(n.func, "attr", getattr(n.func, "id", ""))
        if name in ("import_module", "__import__"):
            ok = bool(n.args) and isinstance(n.args[0], ast.Constant)
        elif name in ("spec_from_file_location", "run_path"):
            path = n.args[1 if name == "spec_from_file_location" else 0:][:1]
            ok = bool(path) and spelled(path[0])
        elif name == "run_module":
            ok = bool(n.args) and isinstance(n.args[0], ast.Constant)
        else:
            continue
        if not ok:
            lines.append(n.lineno)
    return lines


def closure(texts: dict, roots=ROOTS, dropped=DROPPED) -> dict:
    """{path: the path that first led to it (None for a root)} for the .py files reached from `roots`.
    `texts` is {path: source} of every .py file of the commit."""
    texts = {p: s for p, s in texts.items() if not is_test(p)}
    graph = select_tests.Graph(_Sources(texts), sorted(texts), [])
    named: dict = {}
    for stem, users in graph.users.items():
        for user in users:
            named.setdefault(user, set()).add(stem)
    by_stem: dict = {}
    for p in texts:
        by_stem.setdefault(p.rsplit("/", 1)[-1][:-3], []).append(p)
    if SELF in texts and SELF not in graph.broken:
        # The names in this file (ROOTS, DROPPED) say what to follow; it loads only what it imports.
        named[SELF] = select_tests.scan(texts[SELF])[0]
    seen = {p: None for p in roots if p in texts}
    todo = list(seen)
    while todo:
        path = todo.pop()
        if path in graph.broken:
            raise ValueError(f"{path} does not parse")
        lines = unresolved_loads(texts[path])
        if lines:
            raise ValueError(f"{path}:{lines[0]} loads by a name that cannot be read from the source")
        for stem in sorted(named.get(path, ())):
            for dep in by_stem.get(stem, ()):
                if dep not in seen and (path, dep) not in dropped:
                    seen[dep] = path
                    todo.append(dep)
    return seen
