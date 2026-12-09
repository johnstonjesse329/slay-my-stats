#!/usr/bin/env python
"""Claude Code PreToolUse hook: deploys go through tools/ship.py.

Claude Code runs this before every Bash/PowerShell call and sends JSON on stdin
({"tool_name": ..., "tool_input": {"command": ...}, "cwd": ...}). Exit 2 blocks the call and
shows stderr to Claude; exit 0 allows it.

Blocked, unless the command is a tools/ship.py call:
  - `git push` that targets gamma or main (explicit refspecs like HEAD:gamma or <sha>:refs/heads/main,
    --all/--mirror, or a bare push while the checked-out branch is gamma or main);
  - running tools/deploy.py to deploy (anything but --lock-status/--help).

This is a guard against mistakes, not a security boundary: indirect shells, scripts and aliases get
past it. The deploy policy itself lives in tools/deploy.py (DEPLOY_NONINTERACTIVE) and tools/ship.py.
Humans pushing by hand never run this.
"""
import json
import re
import shlex
import subprocess
import sys

PROTECTED = ("gamma", "main")
SHIP_GAMMA = "python tools/ship.py gamma"
SHIP_PROD = "python tools/ship.py prod --confirm-prod <sha7>   (prod needs the owner's approved sha7; run it without --confirm-prod to see the plan)"
MESSAGE = ("Blocked: deploys and pushes to gamma/main go through tools/ship.py, which plans, pins the "
           "commit, sets the flags and watches the run.\n  gamma: {gamma}\n  prod:  {prod}\n"
           "Reason: {why}")


def split_segments(command: str) -> list[str]:
    return [s.strip() for s in re.split(r"&&|\|\||;|\||\r?\n|`|\$\(|\)", command) if s.strip()]


def tokens(segment: str) -> list[str]:
    try:
        return shlex.split(segment, posix=False)
    except ValueError:
        return segment.split()


def current_branch(cwd) -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=cwd or None, capture_output=True,
                              text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def ref_branch(ref: str, cwd) -> str:
    """The branch a push refspec's destination names ('HEAD' resolves to the checked-out branch)."""
    ref = ref.strip("'\"").lstrip("+")
    dest = ref.split(":", 1)[1] if ":" in ref else ref
    dest = dest.removeprefix("refs/heads/")
    return current_branch(cwd) if dest == "HEAD" else dest


def push_target(toks: list[str], cwd) -> str | None:
    """The protected branch this git push would update, or None."""
    low = [t.strip("'\"") for t in toks]
    if "git" not in [t.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].removesuffix(".exe") for t in low[:1]]:
        return None
    if "push" not in low:
        return None
    args = low[low.index("push") + 1:]
    if any(a in ("--all", "--mirror") for a in args):
        return "--all/--mirror"
    positional = [a for a in args if not a.startswith("-")]
    # The first positional is the remote (when there is one); the rest are refspecs.
    refspecs = positional[1:]
    if not refspecs:
        cur = current_branch(cwd)
        return cur if cur in PROTECTED else None
    for r in refspecs:
        b = ref_branch(r, cwd)
        if b in PROTECTED:
            return b
    return None


def is_ship(toks: list[str]) -> bool:
    return any(t.strip("'\"").replace("\\", "/").endswith("tools/ship.py") or t.strip("'\"") == "ship.py" for t in toks[:4])


def deploy_call(toks: list[str]) -> bool:
    low = [t.strip("'\"").replace("\\", "/") for t in toks]
    if not any(t.endswith("tools/deploy.py") or t == "deploy.py" for t in low[:4]):
        return False
    return not any(a in ("--lock-status", "--help", "-h") for a in low)


def check(command: str, cwd=None) -> str | None:
    """None to allow, or the reason to block."""
    for seg in split_segments(command):
        toks = tokens(seg)
        if not toks or is_ship(toks):
            continue
        b = push_target(toks, cwd)
        if b:
            return f"`git push` to {b} outside tools/ship.py: {seg[:120]}"
        if deploy_call(toks):
            return f"direct tools/deploy.py run outside tools/ship.py: {seg[:120]}"
    return None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        if payload.get("tool_name") not in ("Bash", "PowerShell"):
            return 0
        command = (payload.get("tool_input") or {}).get("command") or ""
        why = check(command, payload.get("cwd"))
    except Exception as e:  # noqa: BLE001 -- a broken guard must be visible but must not wedge every command
        print(f"claude_push_guard: could not check this command ({type(e).__name__}: {e}); allowing it.", file=sys.stderr)
        return 0
    if why:
        print(MESSAGE.format(gamma=SHIP_GAMMA, prod=SHIP_PROD, why=why), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
