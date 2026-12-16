"""
tools/install_shared_hooks.py - Run the universal git hooks in every worktree of this repo.

    python tools/install_shared_hooks.py [--offline] [--uninstall]

Why: core.hooksPath is shared by every worktree, and it may point at one checkout's githooks folder that
sits on an old branch. The hooks every branch needs (the pushed-history guard, the pull of main after a
checkout of main) are then missing or stale. This tool installs them once, from origin/main.

What it does:
  1. `git fetch origin main` (a failure refuses the install; --offline uses the cached origin/main and says so),
     then resolves refs/remotes/origin/main to one SHA.
  2. Extracts from that SHA exactly what the universal hooks need (tools/check_pushed_history.py, the
     sibling modules it imports, githooks/post-checkout as the pull logic) into a staging folder, checks every
     step, and publishes it atomically as <git common dir>/shared-hooks/.
  3. Records the CURRENT core.hooksPath as the delegate folder: hooks that are branch-specific
     (pre-commit, the deploy checks in pre-push, ...) keep running from there, as today.
  4. Writes a wrapper for every hook found in the delegate folder, plus pre-push and post-checkout, and points
     core.hooksPath (common config) at shared-hooks/. Needs <git common dir>/old-history-shas.txt.

Wrappers:
  pre-push       spools stdin once, runs the universal guard from the installed copy (cwd = the pushing
                 worktree), then runs the delegate pre-push with the same arguments and stdin. Any failure
                 refuses the push. The delegate may run its own history check too: the guard then runs twice.
  post-checkout  checking out main (branch checkout, clean tree, no rebase/bisect) pulls origin main
                 fast-forward only. A failure warns and exits 0 (the checkout already happened). The
                 delegate post-checkout runs afterwards unless it carries the same pull logic.
  anything else  runs the delegate's hook with the same arguments and stdin; absent means success.

Every wrapper exports SHARED_HOOKS=1 before it calls a branch hook. A branch hook run without it (git ran
githooks/ directly because core.hooksPath points there) prints "SHARED HOOKS NOT ACTIVE" with the fix; a
branch pre-push also refuses.

--uninstall restores the core.hooksPath value recorded at install (or unsets it) and leaves shared-hooks/ on disk.
Re-run after main changes the guard.
"""
import argparse
import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SHARED = "shared-hooks"
OLD_HISTORY = "old-history-shas.txt"
GUARD = "tools/check_pushed_history.py"
PULL_SRC = "githooks/post-checkout"
PULL_DST = "post-checkout-pull.sh"
ALWAYS = ("pre-push", "post-checkout")
KNOWN_HOOKS = {
    "applypatch-msg", "pre-applypatch", "post-applypatch", "pre-commit", "pre-merge-commit", "prepare-commit-msg",
    "commit-msg", "post-commit", "pre-rebase", "post-checkout", "post-merge", "pre-push", "pre-receive", "update",
    "proc-receive", "post-receive", "post-update", "reference-transaction", "push-to-checkout", "pre-auto-gc",
    "post-rewrite", "sendemail-validate", "fsmonitor-watchman", "p4-changelist", "p4-prepare-changelist",
    "p4-post-changelist", "p4-pre-submit", "post-index-change",
}


class Refuse(Exception):
    pass


def git(*args: str, check: bool = True, cwd=None, binary: bool = False):
    got = subprocess.run(["git", *args], capture_output=True, cwd=cwd)
    if check and got.returncode != 0:
        raise Refuse(f"git {' '.join(args)} failed: {got.stderr.decode('utf-8', 'replace').strip()}")
    return got.stdout if binary else got.stdout.decode("utf-8", "replace")


def posix(p) -> str:
    return Path(p).as_posix()


def blob(sha: str, path: str) -> bytes:
    return git("cat-file", "blob", f"{sha}:{path}", binary=True)


def sibling_modules(sha: str, path: str, seen: dict[str, bytes]) -> None:
    """Collect `path` and every tools/<module>.py it imports (recursively) from the tree at `sha`."""
    if path in seen:
        return
    data = blob(sha, path)
    if not data.strip():
        raise Refuse(f"{path} is empty at {sha[:9]}")
    try:
        tree = ast.parse(data.decode("utf-8"))
    except (SyntaxError, UnicodeDecodeError) as e:
        raise Refuse(f"{path} at {sha[:9]} does not parse: {e}")
    seen[path] = data
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module.split(".")[0])
    for name in sorted(names):
        cand = f"tools/{name}.py"
        if subprocess.run(["git", "cat-file", "-e", f"{sha}:{cand}"], capture_output=True).returncode == 0:
            sibling_modules(sha, cand, seen)


# --- wrappers ---------------------------------------------------------------------------------------------------

PRELUDE = """#!/bin/sh
# Shared hook '{name}' (installed by tools/install_shared_hooks.py; do not edit, re-run the installer).
# Every path handed to a native program (python.exe) must be a Windows mixed path (E:/dir with spaces):
# Git Bash's /e/dir form is only converted for native programs when MSYS_NO_PATHCONV is unset.
here=$(cd "$(dirname "$0")" && {{ pwd -W 2>/dev/null || cygpath -m "$PWD" 2>/dev/null || pwd; }}) || {{ echo "shared hook {name}: cannot locate its folder" >&2; exit 1; }}
delegate=$(cat "$here/delegate-dir" 2>/dev/null)
run_delegate() {{
    h="$delegate/$1"
    shift
    [ -n "$delegate" ] && [ -f "$h" ] || return 0
    if [ -x "$h" ]; then "$h" "$@"; else sh "$h" "$@"; fi
}}
# Tells the branch hooks they were started by the shared hooks (they warn, or refuse a push, without it).
export SHARED_HOOKS=1
"""

GENERIC = PRELUDE + """run_delegate "{name}" "$@"
exit $?
"""

PRE_PUSH = PRELUDE + """export PYTHONDONTWRITEBYTECODE=1
refuse() {{ echo "shared hook pre-push: REFUSING THE PUSH: $1" >&2; exit 1; }}
guard="$here/tools/check_pushed_history.py"
[ -f "$guard" ] || refuse "the installed guard is missing ($guard); re-run tools/install_shared_hooks.py"
common=$(git rev-parse --path-format=absolute --git-common-dir) || refuse "cannot find the git common dir"
[ -f "$common/{old}" ] || refuse "$common/{old} is missing, so rewritten history cannot be detected"
py=""
for cand in python3 python; do
    if command -v "$cand" >/dev/null 2>&1 && "$cand" -c "import sys" >/dev/null 2>&1; then py="$cand"; break; fi
done
[ -n "$py" ] || refuse "no working python found to run the guard"
spool=$(mktemp "${{TMPDIR:-/tmp}}/smst-prepush.XXXXXX") || refuse "cannot create a temp file for the push lines"
trap 'rm -f "$spool"' EXIT
trap 'exit 1' HUP INT TERM
cat > "$spool" || refuse "cannot copy the push lines to $spool"
"$py" "$guard" "$@" < "$spool" || refuse "the pushed-history guard failed (see above)"
run_delegate pre-push "$@" < "$spool"
status=$?
[ "$status" -eq 0 ] || echo "shared hook pre-push: the branch's own pre-push hook failed (status $status)" >&2
exit $status
"""

POST_CHECKOUT = PRELUDE + """warn() {{ echo "shared hook post-checkout: WARNING: $1 (the checkout itself is done)" >&2; }}
pull_main() {{
    [ "$3" = "1" ] || return 0
    [ "$(git symbolic-ref -q HEAD 2>/dev/null)" = "refs/heads/main" ] || return 0
    for marker in rebase-merge rebase-apply BISECT_LOG; do
        [ -e "$(git rev-parse --git-path "$marker")" ] && return 0
    done
    if [ -n "$(git status --porcelain --untracked-files=no 2>/dev/null)" ]; then
        warn "main was not updated: the working tree has uncommitted changes; run: git pull --ff-only origin main"
        return 0
    fi
    pull="$here/{pull}"
    [ -f "$pull" ] || {{ warn "the installed pull logic is missing; re-run tools/install_shared_hooks.py"; return 0; }}
    sh "$pull" "$@" || warn "main was not updated (see above)"
    return 0
}}
pull_main "$@"
# The delegate may carry the same pull logic: do not pull twice.
if [ -n "$delegate" ] && [ -f "$delegate/post-checkout" ] && grep -q SMST_POST_CHECKOUT_PULL "$delegate/post-checkout"; then
    exit 0
fi
run_delegate post-checkout "$@"
exit $?
"""


def wrapper_text(name: str) -> str:
    if name == "pre-push":
        return PRE_PUSH.format(name=name, old=OLD_HISTORY)
    if name == "post-checkout":
        return POST_CHECKOUT.format(name=name, pull=PULL_DST)
    return GENERIC.format(name=name)


# --- install ----------------------------------------------------------------------------------------------------

def common_dir() -> Path:
    return Path(git("rev-parse", "--path-format=absolute", "--git-common-dir").strip())


def local_hooks_path(common: Path):
    got = subprocess.run(["git", "config", "--file", str(common / "config"), "--get", "core.hooksPath"],
                         capture_output=True)
    return got.stdout.decode("utf-8", "replace").strip() if got.returncode == 0 else None


def worktree_overrides(common: Path) -> list[str]:
    out = []
    if git("config", "--bool", "--get", "extensions.worktreeConfig", check=False).strip() != "true":
        return out
    for ln in git("worktree", "list", "--porcelain").splitlines():
        if ln.startswith("worktree "):
            wt = ln[9:]
            got = subprocess.run(["git", "-C", wt, "config", "--worktree", "--get", "core.hooksPath"],
                                 capture_output=True)
            if got.returncode == 0 and got.stdout.strip():
                out.append(f"{wt}: {got.stdout.decode('utf-8', 'replace').strip()}")
    return out


def read_state(shared: Path):
    try:
        return json.loads((shared / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def publish(staging: Path, final: Path, common: Path) -> None:
    if not final.exists():
        os.rename(staging, final)
        return
    old = Path(tempfile.mkdtemp(prefix=f"{SHARED}.old.", dir=common))
    old.rmdir()
    try:
        os.rename(final, old)
    except OSError as e:
        raise Refuse(f"cannot replace {final} (a hook may be running; try again): {e}")
    try:
        os.rename(staging, final)
    except OSError as e:
        os.rename(old, final)
        raise Refuse(f"cannot publish {final}: {e}")
    shutil.rmtree(old, ignore_errors=True)


def install(offline: bool) -> int:
    common = common_dir()
    shared = common / SHARED
    if not (common / OLD_HISTORY).is_file():
        raise Refuse(f"{common / OLD_HISTORY} does not exist; the guard needs the list of old-history SHAs "
                     "(one per line) before the hooks can be shared")
    if offline:
        print("--offline: using the cached refs/remotes/origin/main, not fetching.")
    else:
        got = subprocess.run(["git", "fetch", "origin", "main"], capture_output=True)
        if got.returncode != 0:
            raise Refuse("git fetch origin main failed (use --offline to install from the cached ref): "
                         + got.stderr.decode("utf-8", "replace").strip())
    sha = git("rev-parse", "--verify", "-q", "refs/remotes/origin/main^{commit}", check=False).strip()
    if not sha:
        raise Refuse("refs/remotes/origin/main does not exist; fetch origin first")

    shared_posix = posix(shared.resolve())
    current_local = local_hooks_path(common)
    state = read_state(shared) if current_local and posix(Path(current_local)) == shared_posix else None
    if state:  # re-install: keep the original delegate and previous value
        delegate, previous = state["delegate"], state["previous"]
    else:
        if current_local and posix(Path(current_local)) == shared_posix:
            raise Refuse(f"core.hooksPath already points at {shared_posix} but its state.json is gone; "
                         "set core.hooksPath back by hand first, then re-run")
        previous = current_local
        effective = git("config", "--get", "core.hooksPath", check=False).strip()
        if effective:
            p = Path(effective)
            delegate = posix(p if p.is_absolute() else Path(git("rev-parse", "--show-toplevel").strip()) / p)
        else:
            delegate = posix(common / "hooks")
    if not Path(delegate).is_dir():
        print(f"warning: delegate folder {delegate} does not exist; only the universal hooks will run.")

    files: dict[str, bytes] = {}
    sibling_modules(sha, GUARD, files)
    pull = blob(sha, PULL_SRC)
    if not pull.strip():
        raise Refuse(f"{PULL_SRC} is empty at {sha[:9]}")

    names = set(ALWAYS)
    if Path(delegate).is_dir():
        names |= {p.name for p in Path(delegate).iterdir() if p.is_file() and p.name in KNOWN_HOOKS}

    staging = Path(tempfile.mkdtemp(prefix=f"{SHARED}.staging.", dir=common))
    try:
        (staging / "tools").mkdir()
        for rel, data in files.items():
            (staging / rel).write_bytes(data)
        (staging / PULL_DST).write_bytes(pull.replace(b"\r\n", b"\n"))
        (staging / "delegate-dir").write_text(delegate + "\n", encoding="utf-8", newline="\n")
        (staging / "SHA").write_text(sha + "\n", encoding="utf-8", newline="\n")
        for name in sorted(names):
            w = staging / name
            w.write_bytes(wrapper_text(name).replace("\r\n", "\n").encode("utf-8"))
            w.chmod(0o755)
        (staging / PULL_DST).chmod(0o755)
        (staging / "state.json").write_text(json.dumps(
            {"sha": sha, "delegate": delegate, "previous": previous, "hooks": sorted(names)}, indent=2) + "\n",
            encoding="utf-8", newline="\n")
        staging.chmod(0o755)
        # Verify what was written: the guard runs, from the staged copy, against an empty push.
        for name in names:
            if not (staging / name).is_file() or (staging / name).stat().st_size == 0:
                raise Refuse(f"staging check: wrapper {name} was not written")
        for rel, data in files.items():
            if (staging / rel).read_bytes() != data:
                raise Refuse(f"staging check: {rel} differs from the blob at {sha[:9]}")
        smoke = subprocess.run([sys.executable, "-B", str(staging / GUARD), "origin"], input=b"", capture_output=True)
        if smoke.returncode != 0:
            raise Refuse("staging check: the staged guard does not run: "
                         + smoke.stderr.decode("utf-8", "replace").strip()[:300])
        publish(staging, shared, common)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    got = subprocess.run(["git", "config", "--file", str(common / "config"), "core.hooksPath", shared_posix],
                         capture_output=True)
    if got.returncode != 0:
        raise Refuse("could not set core.hooksPath: " + got.stderr.decode("utf-8", "replace").strip())
    print(f"installed origin/main {sha}")
    print(f"core.hooksPath: {shared_posix}")
    print(f"previous core.hooksPath: {previous if previous else '(unset in the repo config)'}")
    print(f"delegate folder: {delegate}")
    print("hooks: " + ", ".join(sorted(names)))
    for o in worktree_overrides(common):
        print(f"warning: a worktree config overrides core.hooksPath, so that worktree skips the shared hooks: {o}")
    return 0


def uninstall() -> int:
    common = common_dir()
    shared = common / SHARED
    state = read_state(shared)
    if not state:
        raise Refuse(f"{shared / 'state.json'} not found: nothing recorded to restore")
    cfg = ["git", "config", "--file", str(common / "config")]
    current = local_hooks_path(common)
    if not current or posix(Path(current)) != posix(shared.resolve()):
        print(f"core.hooksPath is {current or '(unset)'}, not the shared folder: left alone.")
        return 0
    prev = state["previous"]
    got = subprocess.run([*cfg, "core.hooksPath", prev] if prev else [*cfg, "--unset", "core.hooksPath"],
                         capture_output=True)
    if got.returncode != 0:
        raise Refuse("could not restore core.hooksPath: " + got.stderr.decode("utf-8", "replace").strip())
    print(f"core.hooksPath restored to: {prev if prev else '(unset)'}; {shared} left on disk.")
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--offline", action="store_true", help="skip the fetch and use the cached origin/main")
    ap.add_argument("--uninstall", action="store_true", help="restore the core.hooksPath recorded at install")
    args = ap.parse_args(argv)
    try:
        return uninstall() if args.uninstall else install(args.offline)
    except Refuse as e:
        print(f"install_shared_hooks: REFUSED: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
