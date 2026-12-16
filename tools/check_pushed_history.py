"""
tools/check_pushed_history.py - Refuse a push whose new commits carry private text or old history.

Run by githooks/pre-push with the hook's arguments and stdin (lines of
`<local ref> <local oid> <remote ref> <remote oid>`):

    python tools/check_pushed_history.py <remote name> [<url>] < ref-lines

For every update that is not a delete, the new commits are those reachable from the pushed
oid and not from any ref of that remote (nor the remote's current oid). A push fails when a
new commit

    * is listed in <git common dir>/superseded-commits.txt (one oid per line): the branch is
      built on history that was rewritten. Move it onto its rewritten twin
      refs/rewritten/<branch> (or rebase onto the current origin branch) and push again.
      Every parent of a merge counts. No file means no superseded commits (fresh clones).
      <git common dir>/old-history-shas.txt (same format) is read the same way: the commits of the
      pre-rewrite history that have a rewritten twin upstream.
    * adds or changes a local-only steering path (see tools/check_owner_quotes.py), or
      keeps one (CLAUDE.md, AGENTS.md or anything under .claude/ except the repo-root .claude/settings.json,
      which is tooling config) in the tree of a pushed tip, or
    * has a message or an added line that tools/check_owner_quotes.py flags.

Tags are checked the same way: the tag message, then the commits behind the tag.
Only new commits are scanned, so a normal push stays fast. Exit status is 1 with every
offending commit listed; 0 otherwise.
"""
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_owner_quotes as oq  # noqa: E402

ZERO = "0" * 40
SUPERSEDED_FILE = "superseded-commits.txt"
OLD_HISTORY_FILE = "old-history-shas.txt"
STEERING_NAMES = ("CLAUDE.md", "AGENTS.md")
SKIP_SUFFIXES = tuple(getattr(oq, "SKIP_SUFFIXES", ())) or (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".zip", ".gz", ".woff", ".woff2", ".ttf", ".bin")


def git(*args: str, check: bool = True) -> str:
    got = subprocess.run(["git", *args], capture_output=True)
    if check and got.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {got.stderr.decode('utf-8', 'replace').strip()}")
    return got.stdout.decode("utf-8", "replace")


def line_hit(line: str) -> bool:
    if hasattr(oq, "is_hit"):
        return oq.is_hit(line)
    return any(p.search(line) for p in oq.PATTERNS)


ALLOWED_TOOLING_PATHS = (".claude/settings.json",)  # repo tooling config at the repo root, not a steering file


def path_is_steering(path: str) -> bool:
    p = path.replace("\\", "/")
    if p in ALLOWED_TOOLING_PATHS:
        return False
    if p.startswith(".claude/") or "/.claude/" in p:
        return True
    if hasattr(oq, "is_local_only"):
        return oq.is_local_only(p)
    # A detector without is_local_only (the mod): its forbidden files plus the usual steering files.
    names = set(getattr(oq, "FORBIDDEN_TRACKED", ())) | {"CLAUDE.md", "AGENTS.md"}
    return p.rsplit("/", 1)[-1] in names or p.startswith(".claude/agents/")


def superseded_oids() -> set[str]:
    common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir").strip())
    out: set[str] = set()
    for name in (SUPERSEDED_FILE, OLD_HISTORY_FILE):
        f = common / name
        if f.is_file():
            out |= {ln.strip().lower() for ln in f.read_text(encoding="utf-8", errors="replace").splitlines()
                    if ln.strip()}
    return out


def tip_steering_paths(oid: str) -> list[str]:
    """Steering files present anywhere in the tree of a pushed tip (an old tip keeps them for good)."""
    obj = oid
    kind = git("cat-file", "-t", oid, check=False).strip()
    if kind == "tag":
        obj = git("rev-parse", oid + "^{commit}", check=False).strip()
    elif kind != "commit":
        return []
    names = git("ls-tree", "-r", "--name-only", "-z", obj).split("\0")
    return sorted(n for n in names if n and path_is_steering(n))


def new_commits(local_oid: str, remote_oid: str, remote: str) -> list[tuple[str, list[str]]]:
    # A push to a bare URL names no remote: fall back to origin so the walk never covers all of history.
    if remote not in git("remote", check=False).split():
        remote = "origin"
    args = ["rev-list", "--parents", local_oid, "--not", f"--remotes={remote}"]
    if remote_oid != ZERO and subprocess.run(["git", "cat-file", "-e", remote_oid],
                                             capture_output=True).returncode == 0:
        args.append(remote_oid)
    out = []
    for ln in git(*args).splitlines():
        parts = ln.split()
        if parts:
            out.append((parts[0], parts[1:]))
    return out


def added_lines(commit: str):
    path, n = None, 0
    for line in git("show", "-m", "-U0", "--format=", "--no-color", "--no-ext-diff", "--no-textconv",
                    commit).splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else None
        elif line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            n = int(m.group(1)) - 1 if m else 0
        elif path and line.startswith("+"):
            n += 1
            if not path.endswith(SKIP_SUFFIXES):
                yield path, n, line[1:]


def scan_commit(commit: str, parents: list[str], superseded: set[str]) -> list[str]:
    reasons = []
    for oid in (commit, *parents):
        if oid.lower() in superseded:
            what = "this commit" if oid == commit else f"parent {oid[:9]}"
            reasons.append(f"{what} is in {SUPERSEDED_FILE} or {OLD_HISTORY_FILE}: the branch is built on rewritten history; move it onto "
                           "its rewritten twin refs/rewritten/<branch> (or rebase onto the current origin branch) "
                           "and push again")
    names = git("diff-tree", "-m", "-r", "--name-only", "--root", "--no-commit-id", "--diff-filter=ACMRT",
                "-z", commit).split("\0")
    for name in sorted({n for n in names if n}):
        if path_is_steering(name):
            reasons.append(f"{name}: steering file is local-only and must not be committed")
    for i, ln in enumerate(git("log", "-1", "--format=%B", commit).splitlines(), 1):
        if line_hit(ln):
            reasons.append(f"commit message line {i}: {ln.strip()[:120]}")
    for f, n, ln in added_lines(commit):
        if line_hit(ln):
            reasons.append(f"{f}:{n}: {ln.strip()[:120]}")
    return reasons


def tag_message_problems(oid: str) -> list[str]:
    if git("cat-file", "-t", oid, check=False).strip() != "tag":
        return []
    body = git("cat-file", "tag", oid).split("\n\n", 1)
    text = body[1] if len(body) > 1 else ""
    return [f"tag message line {i}: {ln.strip()[:120]}" for i, ln in enumerate(text.splitlines(), 1) if line_hit(ln)]


def check(remote: str, ref_lines: list[str]) -> list[str]:
    superseded = superseded_oids()
    problems: list[str] = []
    seen: set[str] = set()
    for raw in ref_lines:
        parts = raw.split()
        if len(parts) < 4:
            continue
        local_ref, local_oid, remote_ref, remote_oid = parts[:4]
        if local_oid == ZERO:
            continue
        if local_ref.startswith("refs/tags/"):
            for r in tag_message_problems(local_oid):
                problems.append(f"{local_ref}: {r}")
        for name in tip_steering_paths(local_oid):
            problems.append(f"{local_ref}: {name}: steering file is local-only and the pushed tip still carries it")
        for commit, parents in new_commits(local_oid, remote_oid, remote):
            if commit in seen:
                continue
            seen.add(commit)
            for r in scan_commit(commit, parents, superseded):
                problems.append(f"{commit[:9]} ({local_ref}): {r}")
    return problems


def main(argv: list[str]) -> int:
    remote = argv[1] if len(argv) > 1 else "origin"
    problems = check(remote, sys.stdin.read().splitlines())
    if problems:
        print("check_pushed_history: refusing this push, its new commits carry private text or old history:",
              file=sys.stderr)
        for p in problems:
            print(f"  {p}", file=sys.stderr)
        return 1
    print("check_pushed_history: ok", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
