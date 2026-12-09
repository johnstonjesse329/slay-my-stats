"""
Fails (exit 1) when a What's new screenshot may show an old design of the page it pictures:

  - a post's header comment declares `screenshot: <file>.webp shows <source file> [, <source file>...]`
    and one of those source files has a commit that is not in the screenshot's last commit's history, or
  - a post uses a screenshot (an <img src="/<file>.webp">) it has no declaration for.

    python tools/check_whatsnew_shots.py [--staged]

--staged (the hook) reads posts, declarations and file existence from the index, and counts a
staged file as committed just now, so a source edited in the same commit as its screenshot passes
and one edited alone fails.

Only posts dated within 7 days of HEAD's commit date (not today's date, so a commit always gets
the same answer) are checked; older posts keep their declarations and are skipped with an INFO line.

Newer means ancestry, not clock time: a source's last commit counts as newer unless it is an
ancestor of the screenshot's last commit (`git merge-base --is-ancestor`), so merges and skewed
clocks can't hide or invent staleness.

List every file that shapes the picture: the page's own code and the shared rendering it loads
(dashboard.css, js/card-face.js, js/render-helpers.js, site/boot.js for the site pages, ...).
All js/*.js are one bundle (run.py _JS_MODULES), so name the ones the page really calls.

Declare each screenshot in the post's header, one line per screenshot, the sources comma-separated
and relative to the repo:

    <!--
    title: Partners page
    screenshot: partners-pair.webp shows js/partners.js
    screenshot: partners-group.webp shows js/partners.js, dashboard.css
    -->

A newer commit that doesn't change what the screenshot shows (a tooltip fix, a phone-only
menu) is accepted by adding `ok-through <sha>` to the line: source commits that are ancestors of
<sha> (which must itself be an ancestor of HEAD) are fine, anything else fails again. Each use prints a note, so it stays visible. Only add it after
looking at the commits and the screenshot.

A screenshot of the game itself (the mod's in-game tips, not a page of this site) is declared
`screenshot: x.webp shows external`; nothing is compared. Screenshot files live in
site/whats-new/screenshots/. Changed the page code? Retake the screenshot and commit it; a
commit that touches both is fine. The pre-commit hook runs this when site/whats-new or a
declared source is in the commit. A declared file that doesn't exist also fails.
"""
import datetime, pathlib, re, subprocess, sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
HEAD = re.compile(r"\A\s*<!--(.*?)-->", re.S)
DECL = re.compile(r"^screenshot:\s*(\S+)\s+shows\s+(.+?)(?:\s+ok-through\s+([0-9a-f]{7,40}))?\s*$", re.I)
IMG = re.compile(r"""<img\b[^>]*\bsrc=["']/([^"']+\.webp)["']""", re.I)
STAGED = "staged"
WINDOW_DAYS = 7


def in_window(post_date: datetime.date, head_date: datetime.date) -> bool:
    """Only recent posts are checked: an old post records what shipped then and freezes."""
    return (head_date - post_date).days <= WINDOW_DAYS


def git(*args, root=ROOT, check=False):
    r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return r if check is None else r


def out(*args, root=ROOT) -> str:
    return git(*args, root=root).stdout.strip()


def last_commit(path: str, root=ROOT, staged: frozenset = frozenset()) -> str | None:
    """Full sha of the newest commit touching path, STAGED if it is staged, None if never committed."""
    if path in staged:
        return STAGED
    return out("log", "-1", "--format=%H", "--", path, root=root) or None


def is_ancestor(a: str, b: str, root=ROOT) -> bool:
    return git("merge-base", "--is-ancestor", a, b, root=root).returncode == 0


def declarations(text: str) -> dict[str, tuple[list[str], str | None]]:
    """{screenshot: ([sources], ok-through sha or None)}"""
    m = HEAD.match(text)
    found = {}
    for line in (m.group(1).splitlines() if m else []):
        d = DECL.match(line.strip())
        if d:
            found[d.group(1)] = ([s.strip() for s in d.group(2).split(",") if s.strip()], d.group(3))
    return found


def staged_files(root=ROOT) -> set[str]:
    return set(out("diff", "--cached", "--name-only", root=root).splitlines())


def check(root=ROOT, use_index: bool = False) -> list[str]:
    """use_index: read posts and file existence from the index and treat staged files as just committed."""
    errors, notes = [], []
    staged = frozenset(staged_files(root)) if use_index else frozenset()
    if use_index:
        tracked = set(out("ls-files", root=root).splitlines())
        read = lambda rel: git("show", f":{rel}", root=root).stdout
        posts = sorted(f for f in tracked if re.fullmatch(r"site/whats-new/[^/]+\.html", f))
    else:
        tracked = {p.relative_to(root).as_posix() for p in (root / "site").rglob("*") if p.is_file()} | \
                  {p.relative_to(root).as_posix() for p in root.glob("*") if p.is_file()} | \
                  {p.relative_to(root).as_posix() for d in ("js", "tools") for p in (root / d).rglob("*") if p.is_file()}
        read = lambda rel: (root / rel).read_text(encoding="utf-8")
        posts = sorted(p.relative_to(root).as_posix() for p in (root / "site" / "whats-new").glob("*.html"))
    head = out("rev-parse", "HEAD", root=root)
    head_date = datetime.date.fromisoformat(out("log", "-1", "--format=%cs", "HEAD", root=root))
    for name in posts:
        m = re.match(r"(\d{4}-\d{2}-\d{2})-", name.rsplit("/", 1)[-1])
        if m and not in_window(datetime.date.fromisoformat(m.group(1)), head_date):
            print(f"check_whatsnew_shots: INFO: {name} is more than {WINDOW_DAYS} days older than HEAD "
                  f"({head_date}), skipped")
            continue
        text = read(name)
        decl = declarations(text)
        for shot in dict.fromkeys(IMG.findall(text)):
            if shot not in decl:
                errors.append(f"{name}: {shot} has no `screenshot: {shot} shows <source file>` line in the header")
        for shot, (sources, ok_sha) in decl.items():
            if f"site/whats-new/screenshots/{shot}" not in tracked:
                errors.append(f"{name}: declared screenshot {shot} is not in site/whats-new/screenshots/")
                continue
            if sources == ["external"]:
                continue
            taken = last_commit(f"site/whats-new/screenshots/{shot}", root, staged)
            if taken is None:
                continue  # new in this commit
            ok_full = None
            if ok_sha:
                ok_full = out("rev-parse", "--verify", "-q", f"{ok_sha}^{{commit}}", root=root)
                if not ok_full or not is_ancestor(ok_full, head, root):
                    errors.append(f"{name}: ok-through {ok_sha} is not a commit in this branch's history")
                    continue
            for src in sources:
                if src not in tracked:
                    errors.append(f"{name}: {shot} shows {src}, which doesn't exist")
                    continue
                newer = last_commit(src, root, staged)
                if newer is None or newer == taken or (newer != STAGED and taken != STAGED and is_ancestor(newer, taken, root)):
                    continue
                if taken == STAGED:
                    continue  # a staged screenshot is the newest thing there is: fresh against every source
                if ok_full and newer != STAGED and is_ancestor(newer, ok_full, root):
                    notes.append(f"note: {shot} is older than {src} ({newer[:7]}), accepted by ok-through {ok_sha}")
                    continue
                errors.append(f"{name}: {shot} (last commit {taken[:7]}) is older than {src} "
                              f"(commit {newer[:7]}). Retake the screenshot and commit it.")
    for n in notes:
        print("check_whatsnew_shots:", n)
    return errors


def main() -> int:
    errors = check(use_index="--staged" in sys.argv[1:])
    for e in errors:
        print("check_whatsnew_shots:", e)
    if errors:
        return 1
    print("check_whatsnew_shots: every screenshot is declared and newer than the code it shows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
