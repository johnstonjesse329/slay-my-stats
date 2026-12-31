"""
tools/check_owner_quotes.py - Keep the owner's words out of the public repo.

Comments, docs and strings state the rule or the reason, never a quote, a
paraphrase, a date or an attribution of an owner remark.

    python tools/check_owner_quotes.py            # every tracked text file
    python tools/check_owner_quotes.py --staged   # lines added in the staged diff (pre-commit)

Exit status is 1, with file:line for each hit. It flags the word "owner" (any
case, not part of an identifier such as ownerSteamId or base.Owner) that is

    - followed within ~40 characters by a date (YYYY-MM-DD), or
    - followed by a double-quoted passage, or
    - followed by said / asked / added / wants / wrote / confirmed / picked / ruled ...

There is no allow list: reword the line instead.

The steering files are local-only (gitignored, copied into worktrees by
tools/worktree_setup.py) and must never be tracked or staged: CLAUDE.md, AGENTS.md and
.claude/agents/, plus the internal review packets under docs/review/. The check fails on any of them too.
"""
import re
import subprocess
import sys

_WORD = r"""(?<![\w.'"`\[/-])owner(?:['\u2019]s)?(?![\w'"`\]\[(.=])"""
_QUOTED = re.compile(_WORD + r""":?\s+(?:\w+\s+){0,3}["\u201c](?![\w.]+["\u201d]\s*[:,\]])""", re.I)
PATTERNS = [
    re.compile(_WORD + r""".{0,40}?\b\d{4}-\d\d-\d\d\b""", re.I),
    _QUOTED,
    re.compile(_WORD + r"""\s+(?:\w+\s+){0,2}?(?:said|asked|added|wants?|wrote|confirmed|picked|ruled|"""
               r"""prefers?|decided|wanted|reacted|rulings?|complaints?|complain\w*|angr\w+|annoy\w*)\b""", re.I),
    re.compile(r"\bhe (?:said|added|asked|wants)\b", re.I),
]
# A code object key, not a remark: it opens the line or follows { or , and its quoted value is one plain token.
# Only the quoted-passage pattern ignores it.
_CODE_KEY = re.compile(r"""(^\s*|[{,]\s*)owner\s*:\s*(["'])[\w.%-]*\2(?=\s*[,}])""")
SKIP_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".zip", ".gz", ".woff", ".woff2", ".ttf", ".bin")


LOCAL_ONLY_FILES = ("CLAUDE.md", "AGENTS.md")
LOCAL_ONLY_PREFIXES = (".claude/agents/", "docs/review/")


def is_local_only(path: str) -> bool:
    """True for a steering file that must stay out of git (any folder level for the two names)."""
    p = path.replace("\\", "/")
    return p.rsplit("/", 1)[-1] in LOCAL_ONLY_FILES or any(p.startswith(x) for x in LOCAL_ONLY_PREFIXES)


def local_only_paths(staged: bool) -> list[str]:
    names = (_git("diff", "--cached", "--name-only", "--diff-filter=ACMR") if staged else _git("ls-files")).splitlines()
    return [n for n in names if is_local_only(n)]


def is_hit(line: str) -> bool:
    no_key = _CODE_KEY.sub(r"\1", line)
    return any(p.search(no_key if p is _QUOTED else line) for p in PATTERNS)


def _git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True, encoding="utf-8", errors="replace")


def tracked_lines():
    for f in _git("ls-files", "-z").split("\0"):
        if not f or f.endswith(SKIP_SUFFIXES):
            continue
        try:
            text = open(f, encoding="utf-8").read()
        except (OSError, UnicodeDecodeError):
            continue
        for i, line in enumerate(text.splitlines(), 1):
            yield f, i, line


def staged_lines():
    path, n = None, 0
    for line in _git("diff", "--cached", "-U0", "--no-color", "--diff-filter=AM").splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else None
        elif line.startswith("@@"):
            n = int(re.search(r"\+(\d+)", line).group(1)) - 1
        elif path and line.startswith("+"):
            n += 1
            if not path.endswith(SKIP_SUFFIXES):
                yield path, n, line[1:]


def main() -> int:
    staged = "--staged" in sys.argv
    hits = [(f, i, l) for f, i, l in (staged_lines() if staged else tracked_lines()) if is_hit(l)]
    for f, i, l in hits:
        print(f"{f}:{i}: {l.strip()[:160]}")
    bad = local_only_paths(staged)
    for p in bad:
        print(f"{p}: steering file is local-only; untrack it (git rm --cached) and keep it gitignored")
    if bad:
        return 1
    if hits:
        print(f"check_owner_quotes: {len(hits)} line(s) quote, date or attribute an owner remark. "
              "State the rule or reason instead (no quote, paraphrase, date or attribution).", file=sys.stderr)
        return 1
    print("check_owner_quotes: ok", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
