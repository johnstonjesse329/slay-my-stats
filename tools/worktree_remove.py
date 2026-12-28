"""Remove git worktrees without ever deleting files in the main checkout.

Usage: python tools/worktree_remove.py <worktree> [...] [--dry-run]
       [--force-dirty] [--unmerged]

Why: on Windows a worktree can hold junctions (and symlinks) into the main
checkout's art folders. `git worktree remove` and `rm -r` follow them and
delete the targets' files. This tool finds every link at any depth, unlinks
each one first (removing only the link), rescans, inventories the main checkout
before and after, then deletes the tree itself with a link-safe walk.

Exit codes: 0 ok, 2 refused, 3 loss detected or verification failed (a main-checkout
entry went missing or a file shrank, or the after-removal check could not run). A
file that only grew or got a newer mtime (another process writing) is a note, not a loss.
"""
from __future__ import annotations

import argparse
import ast
import os
import shutil
import stat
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


def inside(path, root) -> bool:
    """True when path is root or anywhere under it."""
    p, r = norm(path), norm(root)
    return p == r or p.startswith(r.rstrip(os.sep) + os.sep)


def list_worktrees(cwd=None) -> list[Path]:
    out = git(["worktree", "list", "--porcelain"], cwd=cwd).stdout
    return [Path(l[len("worktree "):]) for l in out.splitlines() if l.startswith("worktree ")]


def is_link(path: str, entry: os.DirEntry | None = None) -> bool:
    """True for symlinks, junctions and any reparse point. Raises on error:
    a path we cannot inspect is never assumed safe."""
    try:
        if entry is not None and entry.is_symlink():
            return True
        st = os.lstat(path)
    except OSError as e:
        raise RuntimeError(f"cannot inspect {path}: {e}")
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & REPARSE:
        return True
    isj = getattr(os.path, "isjunction", None)
    return bool(isj and isj(path))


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


def _safe_rel_name(name) -> bool:
    """A single top-level folder name: no separators, drive, '.' or '..'."""
    if not isinstance(name, str) or not name.strip() or name != name.strip() or not name.strip("."):
        return False  # Windows trims trailing spaces and dots, so ". " or ".. " would mean the checkout
    return not any(c in name for c in "/\\:")


def load_art_dirs(main: Path) -> tuple[str, ...]:
    """BAKED_ART_DIRS as committed at BASE_REF (read with git, never from this
    script's own worktree, which may be stale, modified or about to be deleted).
    Raises RuntimeError on any problem."""
    where = f"{BASE_REF}:tools/deploy.py"
    try:
        src = git(["show", where], cwd=main).stdout
        tree = ast.parse(src)
        value = None
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "BAKED_ART_DIRS" for t in node.targets):
                value = ast.literal_eval(node.value)
                break
    except (OSError, SyntaxError, ValueError) as e:
        raise RuntimeError(f"cannot read BAKED_ART_DIRS from {where}: {e}")
    if value is None:
        raise RuntimeError(f"BAKED_ART_DIRS not found in {where}")
    if not isinstance(value, tuple) or not value or not all(_safe_rel_name(v) for v in value):
        raise RuntimeError("BAKED_ART_DIRS is not a non-empty tuple of safe relative "
                           f"directory names: {value!r}")
    return value


def plan_roots(main: Path, art_dirs: tuple[str, ...]) -> tuple[str, ...]:
    """Roots to monitor. Every baked art dir must exist (fail closed);
    encounter_art and local_data are included only when present."""
    def state(name: str) -> str:
        try:
            st = os.stat(main / name)
        except FileNotFoundError:
            return "absent"
        except OSError as e:
            raise RuntimeError(f"cannot inspect monitored root {main / name}: {e}")
        if not stat.S_ISDIR(st.st_mode):
            raise RuntimeError(f"monitored root {main / name} exists but is not a directory")
        return "dir"

    missing = [d for d in art_dirs if state(d) == "absent"]
    if missing:
        raise RuntimeError(f"baked art dir(s) missing from the main checkout: {missing}")
    return (*art_dirs, *(n for n in ("encounter_art", "local_data") if state(n) == "dir"))


def protected_conflict(p: Path, main: Path, roots: tuple[str, ...]) -> str | None:
    """Why target p must not be removed because of the monitored roots, or None.
    Refuses a target inside, equal to or containing a root; targets under the
    EXCLUDED worktree folders are the normal place for worktrees and are fine."""
    names = dict.fromkeys((*roots, "encounter_art", "local_data"))
    # An excluded folder only counts if it really resolves inside local_data: a junction
    # planted at local_data/worktrees pointing into art must not exempt anything.
    ld = (main / "local_data").resolve()
    excluded = [x for x in ((main / e).resolve() for e in EXCLUDED) if inside(x, ld) and x != ld]
    for name in names:
        r = main / name
        if inside(r, p):
            return f"it contains the protected folder {r}"
        if inside(p, r) and not any(inside(p, x) for x in excluded):
            return f"it is inside the protected folder {r}"
    return None


EXCLUDED = ("local_data/deploy-build", "local_data/worktrees", "local_data/feedback/worktrees",
            "local_data/ready-builds")   # tools/export_check.py makes and removes these
# Rewritten while we run (tools/work_status.py --watch), so left out of the before/after
# check only: unlike EXCLUDED, these stay protected as removal targets.
LIVE = ("local_data/progress",)


def inventory(root: Path, skip: tuple[str, ...] = ()) -> dict[str, tuple]:
    """relative path -> (size, mtime_ns) for every entry under root. Links are
    recorded, never followed. Size+mtime rather than sha256: art is thousands of
    files and the check has to stay quick."""
    out: dict[str, tuple] = {}
    skip_n = tuple(x.rstrip("/") for x in skip)
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                entries = list(it)
        except OSError as e:
            raise RuntimeError(f"cannot scan {d}: {e}")
        for e in entries:
            rel = os.path.relpath(e.path, root.parent).replace(os.sep, "/")
            if any(rel == x or rel.startswith(x + "/") for x in skip_n):
                continue
            st = os.lstat(e.path)
            if e.is_dir(follow_symlinks=False) and not is_link(e.path, e):
                # presence only: a directory's size/mtime changes whenever a
                # child (such as a nested worktree) is added or removed
                out[rel] = ("dir",)
                stack.append(Path(e.path))
            else:
                out[rel] = (st.st_size, st.st_mtime_ns)
    return out


def snapshot(main: Path, roots: tuple[str, ...],
             skip_abs: tuple[Path, ...] = ()) -> dict[str, tuple]:
    skip = [*EXCLUDED, *LIVE]
    for sp in skip_abs:
        try:
            skip.append(Path(sp).relative_to(main).as_posix())
        except ValueError:
            pass
    snap: dict[str, tuple] = {}
    for name in roots:
        p = main / name
        if not p.is_dir():
            raise RuntimeError(f"monitored root {p} is missing or not a directory")
        snap.update(inventory(p, tuple(skip)))
    return snap


def _is_loss(old, new) -> bool:
    """A removal can only delete entries or truncate files, so only those count."""
    if new is None:
        return True
    if old == ("dir",) or new == ("dir",):
        return old != new  # a dir replaced by a file, or a file by a dir
    return new[0] < old[0]


def diff_loss(before: dict, after: dict) -> list[str]:
    return [f"{k}: before={v} after={after.get(k, 'MISSING')}"
            for k, v in sorted(before.items()) if _is_loss(v, after.get(k))]


def diff_changed(before: dict, after: dict) -> list[str]:
    """Entries that changed but are not a loss (grown or newer): another process."""
    return [f"{k}: before={v} after={after[k]}"
            for k, v in sorted(before.items())
            if k in after and after[k] != v and not _is_loss(v, after[k])]


def _drop_link(path: str) -> None:
    try:
        os.rmdir(path)  # junction or directory symlink: removes the link only
    except OSError:
        os.unlink(path)


def _hook(path: str) -> None:
    """Test seam: called before each entry is examined during deletion."""


def safe_rmtree(root: str) -> None:
    """Delete a tree without ever following a link. Every entry is re-lstat'ed
    right before it is descended into or deleted, and the whole chain of
    directories from the root down to it is re-checked (still not a link, same
    device and inode) before each child operation. A swap is refused and
    nothing more is touched.

    Known and accepted: the instant between the last check and the unlink/rmdir
    call itself can still be raced by another process relinking the tree. That
    is not material for accidental cleanup; only a concurrent process doing it
    on purpose could hit it.
    """
    root_dev = os.lstat(root).st_dev
    chain: list[tuple[str, tuple]] = []

    def verify() -> None:
        for dpath, ident in chain:
            st = os.lstat(dpath)
            if is_link(dpath) or (st.st_dev, st.st_ino) != ident:
                raise RuntimeError(f"{dpath} changed (link or new identity) during removal; "
                                   "stopped, nothing further touched")

    def rm(d: str) -> None:
        if is_link(d):
            _drop_link(d)
            return
        st = os.lstat(d)
        if st.st_dev != root_dev:
            raise RuntimeError(f"{d} is on a different device than the worktree root")
        chain.append((d, (st.st_dev, st.st_ino)))
        try:
            with os.scandir(d) as it:
                entries = [e.path for e in it]
            for path in entries:
                _hook(path)
                verify()
                if is_link(path):
                    _drop_link(path)
                elif stat.S_ISDIR(os.lstat(path).st_mode):
                    rm(path)
                else:
                    try:
                        os.unlink(path)
                    except PermissionError:
                        os.chmod(path, stat.S_IWRITE)
                        os.unlink(path)
            verify()
            os.rmdir(d)
        finally:
            chain.pop()

    rm(root)


def remove_tree_step(path: Path, cwd: Path) -> None:
    safe_rmtree(str(path))
    git(["worktree", "prune"], cwd=cwd)


def remove_one(wt: str, args, main: Path, here: Path, roots: tuple[str, ...]) -> int:
    p = Path(wt).resolve()
    registered = {norm(w): w for w in list_worktrees(here)}
    if norm(p) not in registered:
        print(f"REFUSED {p}: not a registered worktree of this repo")
        return EXIT_REFUSED
    if norm(p) == norm(main):
        print(f"REFUSED {p}: it is the main checkout")
        return EXIT_REFUSED
    conflict = protected_conflict(p, main, roots)
    if conflict:
        print(f"REFUSED {p}: {conflict}")
        return EXIT_REFUSED
    top = git(["rev-parse", "--show-toplevel"], cwd=p, check=False)
    if top.returncode != 0 or norm(top.stdout.strip()) != norm(p):
        print(f"REFUSED {p}: git does not report it as its own top-level folder "
              f"({top.stdout.strip() or top.stderr.strip()})")
        return EXIT_REFUSED
    # The after-check runs from this script and this folder: if either lives in
    # the worktree being deleted, the check cannot run and reports a false loss.
    # Path.cwd() is checked as well as `here` (the same folder in normal use).
    for what, own in (("this script", Path(__file__)), ("the current folder", Path.cwd()),
                      ("the current folder", here)):
        if inside(own, p):
            print(f"REFUSED {p}: {what} is inside it; run the copy in the repo folder "
                  f"or another worktree, from outside {p}")
            return EXIT_REFUSED
    links = find_links(p)
    # git follows junctions and lists their targets as untracked. Ignore only
    # those "??" entries; the link itself and tracked/index changes still count.
    prefixes = [os.path.relpath(l, p).replace(os.sep, "/") for l in links]
    lines = git(["status", "--porcelain", "--untracked-files=all"], cwd=p).stdout.splitlines()
    status = chr(10).join(
        l for l in lines
        if not (l.startswith("?? ") and any(
            l[3:].strip('"').startswith(x + "/") for x in prefixes)))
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
    try:
        before = snapshot(main, roots, (p,))
    except Exception as e:
        print(f"REFUSED {p}: cannot take the baseline snapshot of the main checkout: {e}")
        return EXIT_REFUSED
    print(f"main checkout snapshot before: {len(before)} entries")
    if args.dry_run:
        print("dry run: nothing changed")
        return 0

    err = interrupt = None
    try:
        for l in links:
            _drop_link(l)
        left = find_links(p)
        if left:
            raise RuntimeError(f"links remain after unlinking: {left}")
        remove_tree_step(p, here)
    except BaseException as e:  # verification below still runs, even on Ctrl+C
        err = e
        if not isinstance(e, Exception):
            interrupt = e
    lost, changed, verify_err = [], [], None
    try:
        after = snapshot(main, roots, (p,))
        lost = diff_loss(before, after)
        changed = diff_changed(before, after)
    except Exception as e:
        verify_err = e
    for c in changed[:5]:
        print(f"note: {c}: changed by another process during the removal, not a loss")
    if len(changed) > 5:
        print(f"note: {len(changed) - 5} more entries changed by another process, not a loss")
    if lost or verify_err:
        if lost:
            print("!!!!!! FILE LOSS IN MAIN CHECKOUT !!!!!!", file=sys.stderr)
            for l in lost[:50]:
                print(f"  {l}", file=sys.stderr)
        else:
            print("!!!!!! CANNOT VERIFY MAIN CHECKOUT AFTER REMOVAL !!!!!!", file=sys.stderr)
            print(f"  after-snapshot failed: {verify_err}", file=sys.stderr)
        if err:
            print(f"  (removal also failed: {err})", file=sys.stderr)
            print(f"  {p} may be partially removed", file=sys.stderr)
        return EXIT_LOSS
    if interrupt is not None:
        print(f"interrupted; {p} may be partially removed. Main checkout verified intact.")
        raise interrupt
    if err:
        print(f"REFUSED {p}: {err}")
        print(f"{p} may be partially removed (something else may hold it open)")
        return EXIT_REFUSED
    print(f"removed {p}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        epilog="exit codes: 0 ok, 2 refused, 3 loss detected or verification failed")
    ap.add_argument("worktrees", nargs="+")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force-dirty", action="store_true")
    ap.add_argument("--unmerged", action="store_true")
    args = ap.parse_args(argv)
    here = Path.cwd()
    try:
        main_co = list_worktrees(here)[0]
        roots = plan_roots(main_co, load_art_dirs(main_co))
        rc = 0
        for wt in args.worktrees:
            r = remove_one(wt, args, main_co, here, roots)
            rc = max(rc, r)
            if r == EXIT_LOSS:
                return r
        return rc
    except RuntimeError as e:
        print(f"REFUSED: {e}")
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
