"""Remove git worktrees without ever deleting files in the main checkout.

Usage: python tools/worktree_remove.py <worktree> [...] [--dry-run]
       [--force-dirty] [--unmerged]

Why: on Windows a worktree can hold junctions (and symlinks) into the main
checkout's art folders. `git worktree remove` and `rm -r` follow them and
delete the targets' files. This tool finds every link at any depth, unlinks
each one first (removing only the link), rescans, snapshots the main checkout
before and after, and only then runs `git worktree remove`.

Exit codes: 0 ok, 2 refused, 3 main-checkout file count dropped.
"""
from __future__ import annotations

import argparse
import ast
import os
import subprocess
import sys
from pathlib import Path

BASE_REF = "origin/gamma"
REPARSE = 0x400
EXIT_REFUSED = 2
EXIT_LOSS = 3


def git(args, cwd=None, check=True):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {r.stderr.strip()}")
    return r


def norm(p) -> str:
    return os.path.normcase(os.path.realpath(str(p)))


def list_worktrees(cwd=None) -> list[Path]:
    out = git(["worktree", "list", "--porcelain"], cwd=cwd).stdout
    return [Path(l[len("worktree "):]) for l in out.splitlines() if l.startswith("worktree ")]


def is_link(path: str, entry: os.DirEntry | None = None) -> bool:
    try:
        if entry is not None and entry.is_symlink():
            return True
        if os.path.islink(path):
            return True
        isj = getattr(os.path, "isjunction", None)
        if isj and isj(path):
            return True
        st = os.lstat(path)
        return bool(getattr(st, "st_file_attributes", 0) & REPARSE)
    except OSError:
        return False


def find_links(root) -> list[str]:
    """Every link under root at any depth; never descends into a link."""
    found: list[str] = []
    stack = [str(root)]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                entries = list(it)
        except OSError as e:
            raise RuntimeError(f"cannot scan {d}: {e}")
        for e in entries:
            if is_link(e.path, e):
                found.append(e.path)
            elif e.is_dir(follow_symlinks=False):
                stack.append(e.path)
    return sorted(found)


def unlink(path: str) -> None:
    if os.path.isdir(path):  # junction or directory symlink: removes the link only
        os.rmdir(path)
    else:
        os.unlink(path)


def baked_art_dirs() -> tuple[str, ...]:
    tree = ast.parse((Path(__file__).parent / "deploy.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "BAKED_ART_DIRS" for t in node.targets):
            return tuple(ast.literal_eval(node.value))
    raise RuntimeError("BAKED_ART_DIRS not found in tools/deploy.py")


def count_files(path: Path) -> int:
    n = 0
    stack = [str(path)]
    while stack:
        d = stack.pop()
        with os.scandir(d) as it:
            for e in it:
                if e.is_dir(follow_symlinks=False):
                    if not is_link(e.path, e):
                        stack.append(e.path)
                else:
                    n += 1
    return n


def snapshot(main: Path) -> dict[str, int]:
    snap: dict[str, int] = {}
    for name in (*baked_art_dirs(), "encounter_art"):
        p = main / name
        if p.is_dir():
            snap[name] = count_files(p)
    ld = main / "local_data"
    if ld.is_dir():
        snap["local_data (entries)"] = sum(1 for _ in os.scandir(ld))
    return snap


def do_git_remove(path: Path, cwd: Path) -> None:
    git(["worktree", "remove", "--force", str(path)], cwd=cwd)


def remove_one(wt: str, args, main: Path, here: Path) -> int:
    p = Path(wt).resolve()
    registered = {norm(w): w for w in list_worktrees(here)}
    if norm(p) not in registered:
        print(f"REFUSED {p}: not a registered worktree of this repo")
        return EXIT_REFUSED
    if norm(p) == norm(main):
        print(f"REFUSED {p}: it is the main checkout")
        return EXIT_REFUSED
    links = find_links(p)
    # git follows junctions and lists their targets as untracked; ignore those.
    prefixes = [os.path.relpath(l, p).replace(os.sep, "/") for l in links]
    lines = git(["status", "--porcelain", "--untracked-files=all"], cwd=p).stdout.splitlines()
    status = "\n".join(
        l for l in lines
        if not any((l[3:].strip('"').rstrip("/") + "/").startswith(x + "/") for x in prefixes))
    if status:
        if not args.force_dirty:
            print(f"REFUSED {p}: dirty (use --force-dirty to discard):\n{status}")
            return EXIT_REFUSED
        print(f"--force-dirty: these changes will be LOST:\n{status}")
    head = git(["rev-parse", "HEAD"], cwd=p).stdout.strip()
    if git(["merge-base", "--is-ancestor", head, BASE_REF], cwd=here, check=False).returncode != 0:
        if not args.unmerged:
            print(f"REFUSED {p}: HEAD is not an ancestor of {BASE_REF} (use --unmerged)")
            return EXIT_REFUSED
        print(f"--unmerged: HEAD {head[:9]} is not in {BASE_REF}")

    print(f"{p}: {len(links)} link(s)")
    for l in links:
        print(f"  link: {l}")
    before = snapshot(main)
    print(f"main checkout snapshot before: {before}")
    if args.dry_run:
        print("dry run: nothing changed")
        return 0

    for l in links:
        unlink(l)
    left = find_links(p)
    if left:
        print(f"REFUSED {p}: links remain after unlinking: {left}")
        return EXIT_REFUSED

    do_git_remove(p, here)
    git(["worktree", "prune"], cwd=here)

    after = snapshot(main)
    print(f"main checkout snapshot after: {after}")
    bad = [(k, v, after.get(k, 0)) for k, v in before.items() if after.get(k, 0) < v]
    if bad:
        for k, b, a in bad:
            print(f"!!!!!! FILE LOSS IN MAIN CHECKOUT: {k}: before={b} after={a} !!!!!!",
                  file=sys.stderr)
        return EXIT_LOSS
    print(f"removed {p}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("worktrees", nargs="+")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force-dirty", action="store_true")
    ap.add_argument("--unmerged", action="store_true")
    args = ap.parse_args(argv)
    here = Path.cwd()
    try:
        main_co = list_worktrees(here)[0]
        rc = 0
        for wt in args.worktrees:
            r = remove_one(wt, args, main_co, here)
            rc = max(rc, r)
            if r == EXIT_LOSS:
                return r
        return rc
    except RuntimeError as e:
        print(f"REFUSED: {e}")
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
