"""
Fails (exit 1) when a What's new screenshot may show an old design of the page it pictures:

  - a post's header comment declares `screenshot: <file>.webp shows <source file> [, <source file>...]`
    and one of those source files has a commit later than the screenshot's last commit, or
  - a post uses a screenshot (an <img src="/<file>.webp">) it has no declaration for.

    python tools/check_whatsnew_shots.py [--staged]

--staged (the hook) counts files in the index as committed now, so a source edited in the same
commit as its screenshot passes and one edited alone fails.

Declare each screenshot in the post's header, one line per screenshot, the sources comma-separated
and relative to the repo:

    <!--
    title: Partners page
    screenshot: partners-pair.webp shows js/partners.js
    screenshot: partners-group.webp shows js/partners.js, dashboard.css
    -->

A newer commit that doesn't change what the screenshot shows (a tooltip fix, a phone-only
menu) is accepted by adding `ok-through <sha>` to the line: commits up to that one are fine,
anything later fails again. Each use prints a note, so it stays visible. Only add it after
looking at the commits and the screenshot.

A screenshot of the game itself (the mod's in-game tips, not a page of this site) is declared
`screenshot: x.webp shows external`; nothing is compared. Screenshot files live in
site/whats-new/screenshots/. Changed the page code? Retake the screenshot and commit it; a
commit that touches both is fine. The pre-commit hook runs this when site/whats-new or a
declared source is in the commit. A declared file that doesn't exist also fails.
"""
import pathlib, re, subprocess, sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
POSTS = ROOT / "site" / "whats-new"
SHOTS = POSTS / "screenshots"
HEAD = re.compile(r"\A\s*<!--(.*?)-->", re.S)
DECL = re.compile(r"^screenshot:\s*(\S+)\s+shows\s+(.+?)(?:\s+ok-through\s+([0-9a-f]{7,40}))?\s*$", re.I)
IMG = re.compile(r"""<img\b[^>]*\bsrc=["']/([^"']+\.webp)["']""", re.I)


def staged_files(root=ROOT) -> set[str]:
    out = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=root, capture_output=True,
                         text=True, stdin=subprocess.DEVNULL).stdout
    return set(out.split())


def last_commit(path: str, root=ROOT, staged: frozenset = frozenset()) -> tuple[str, int] | None:
    """(short sha, commit time) of the newest commit touching path, or None if never committed.
    A path in `staged` (the pre-commit hook's commit in the making) counts as committed just now."""
    if path in staged:
        return ("staged", 2**62)
    out = subprocess.run(["git", "log", "-1", "--format=%h %ct", "--", path], cwd=root,
                         capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout.split()
    return (out[0], int(out[1])) if out else None


def declarations(text: str) -> dict[str, tuple[list[str], str | None]]:
    """{screenshot: ([sources], ok-through sha or None)}"""
    m = HEAD.match(text)
    found = {}
    for line in (m.group(1).splitlines() if m else []):
        d = DECL.match(line.strip())
        if d:
            found[d.group(1)] = ([s.strip() for s in d.group(2).split(",") if s.strip()], d.group(3))
    return found


def check(root=ROOT, staged: frozenset = frozenset()) -> list[str]:
    errors = []
    posts, shots = root / "site" / "whats-new", root / "site" / "whats-new" / "screenshots"
    for post in sorted(posts.glob("*.html")):
        text = post.read_text(encoding="utf-8")
        decl = declarations(text)
        name = post.relative_to(root).as_posix()
        for shot in dict.fromkeys(IMG.findall(text)):
            if shot not in decl:
                errors.append(f"{name}: {shot} has no `screenshot: {shot} shows <source file>` line in the header")
        for shot, (sources, ok_sha) in decl.items():
            if not (shots / shot).is_file():
                errors.append(f"{name}: declared screenshot {shot} is not in site/whats-new/screenshots/")
                continue
            if sources == ["external"]:
                continue
            taken = last_commit(f"site/whats-new/screenshots/{shot}", root, staged)
            if taken is None:
                continue  # not committed yet: it is new in this commit
            for src in sources:
                if not (root / src).is_file():
                    errors.append(f"{name}: {shot} shows {src}, which doesn't exist")
                    continue
                newer = last_commit(src, root, staged)
                if ok_sha and newer:
                    t = subprocess.run(["git", "show", "-s", "--format=%ct", ok_sha], cwd=root, capture_output=True,
                                       text=True, stdin=subprocess.DEVNULL).stdout.strip()
                    if not t:
                        errors.append(f"{name}: ok-through {ok_sha} is not a commit")
                        continue
                    if newer[1] <= int(t):
                        if newer[1] > taken[1]:
                            print(f"check_whatsnew_shots: note: {shot} is older than {src} ({newer[0]}), "
                                  f"accepted by ok-through {ok_sha}")
                        continue
                if newer and newer[1] > taken[1]:
                    errors.append(f"{name}: {shot} (last commit {taken[0]}) is older than {src} "
                                  f"(commit {newer[0]}). Retake the screenshot and commit it.")
    return errors


def main() -> int:
    errors = check(staged=frozenset(staged_files()) if "--staged" in sys.argv[1:] else frozenset())
    for e in errors:
        print("check_whatsnew_shots:", e)
    if errors:
        return 1
    print("check_whatsnew_shots: every screenshot is declared and newer than the code it shows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
