"""Where this PC keeps its S3 copies: one folder beside the main checkout, whichever checkout or
worktree asks, so a worktree somewhere else does not start empty and download everything again."""
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent


def main_checkout(checkout=_REPO_ROOT) -> Path:
    """The main checkout of a linked worktree, whose .git is a file
    "gitdir: <main>/.git/worktrees/<name>". Any other folder is returned as it is."""
    checkout = Path(checkout)
    try:
        text = (checkout / ".git").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):  # a .git folder (the main checkout) or none (a deploy export)
        return checkout
    if not text.startswith("gitdir:"):
        return checkout
    gitdir = (checkout / text[len("gitdir:"):].strip()).resolve()
    if gitdir.parent.name == "worktrees" and gitdir.parent.parent.name == ".git":
        return gitdir.parent.parent.parent
    return checkout


def folder(checkout=_REPO_ROOT) -> Path:
    return main_checkout(checkout).parent / "smst-s3-cache"
