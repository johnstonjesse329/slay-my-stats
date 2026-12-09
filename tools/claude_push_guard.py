#!/usr/bin/env python
"""Claude Code PreToolUse hook: deploys go through tools/ship.py.

Claude Code runs this before every Bash/PowerShell call and sends JSON on stdin
({"tool_name": ..., "tool_input": {"command": ...}, "cwd": ...}). Exit 2 blocks the call and
shows stderr to Claude; exit 0 allows it. It needs nothing from the environment (no
$CLAUDE_PROJECT_DIR): register it by absolute path (see tools/claude_settings_parent.json) and it
finds the repo from the command (`git -C <dir>`, a preceding `cd <dir>`) or the payload's cwd.

Blocked, unless the command is a tools/ship.py call:
  - `git push` whose destination resolves to gamma or main in a repo whose origin is slay-my-stats.
    The destination is read from every refspec (whatever the source expression: HEAD:gamma,
    <sha>:refs/heads/main, "$(git rev-parse HEAD)":gamma), from --all/--mirror, and for a bare push
    from @{push}, then @{upstream}, then the branch name. Option values (-o gamma) are not refspecs.
  - running tools/deploy.py (also `python -m tools.deploy`) to deploy: anything but --lock-status/--help.
  - the same inside `pwsh/powershell -c/-Command`, `bash/sh -c` and `cmd /c` strings.

Pushes in other repos are allowed. A guard failure (bad input, a crash) is allowed with a stderr warning,
never a block of every command. It is a guard against mistakes, not a security boundary: scripts and
aliases get past it. The policy itself lives in tools/deploy.py and tools/ship.py.
"""
import json
import os
import re
import shlex
import subprocess
import sys

PROTECTED = ("gamma", "main")
ORIGIN_MARKER = os.environ.get("PUSH_GUARD_ORIGIN", "slay-my-stats").lower()
SHIP_GAMMA = "python tools/ship.py gamma"
SHIP_PROD = "python tools/ship.py prod --confirm-prod <sha7>   (prod needs the owner's approved sha7; run it without --confirm-prod to see the plan)"
MESSAGE = ("Blocked: deploys and pushes to gamma/main go through tools/ship.py, which plans, pins the "
           "commit, sets the flags and watches the run.\n  gamma: {gamma}\n  prod:  {prod}\n"
           "Reason: {why}")
SHELLS = {"pwsh": ("-c", "-command", "-commandwithargs"), "powershell": ("-c", "-command"),
          "bash": ("-c",), "sh": ("-c",), "zsh": ("-c",), "cmd": ("/c", "/k")}
PUSH_VALUE_OPTS = {"-o", "--push-option", "--receive-pack", "--exec", "--repo"}
MAX_DEPTH = 4


def split_segments(command: str) -> list[str]:
    """Split on && || ; | and newlines. Never inside $( ) or quotes' content that matters: a refspec
    like "$(git rev-parse HEAD)":gamma stays whole, because $( ) is not a separator."""
    parts, buf, quote = [], [], ""
    i = 0
    while i < len(command):
        c = command[i]
        if quote:
            buf.append(c)
            if c == quote:
                quote = ""
        elif c in "'\"":
            quote = c
            buf.append(c)
        elif command.startswith(("&&", "||"), i):
            parts.append("".join(buf))
            buf = []
            i += 1
        elif c in ";|\n\r":
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(c)
        i += 1
    parts.append("".join(buf))
    return [p.strip().lstrip("(&").strip().rstrip(")") if p.strip().startswith(("(", "&")) else p.strip()
            for p in parts if p.strip()]


def unquote(t: str) -> str:
    t = t.strip()
    while len(t) >= 2 and t[0] == t[-1] and t[0] in "'\"":
        t = t[1:-1]
    return t


def tokens(segment: str) -> list[str]:
    try:
        return shlex.split(segment, posix=False)
    except ValueError:
        return segment.split()


def base(t: str) -> str:
    return unquote(t).replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")


def fix_path(p: str, cwd) -> str:
    """A path as the command wrote it, made usable: Git Bash /e/x -> E:/x, relative -> under cwd."""
    p = unquote(p)
    m = re.match(r"^/([a-zA-Z])(/.*)?$", p)
    if m and os.name == "nt":
        p = f"{m.group(1).upper()}:{m.group(2) or '/'}"
    if cwd and not os.path.isabs(p):
        p = os.path.join(cwd, p)
    return os.path.normpath(p)


def git_out(cwd, *args) -> str:
    try:
        p = subprocess.run(["git", *args], cwd=cwd or None, capture_output=True, text=True, timeout=10)
        return p.stdout.strip() if p.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def is_our_repo(cwd, remote: str) -> bool:
    """True when the repo at cwd (or the URL named as the remote) is slay-my-stats."""
    r = unquote(remote or "")
    if r and ("/" in r or ":" in r or "\\" in r) and ORIGIN_MARKER in r.lower():
        return True
    url = git_out(cwd, "remote", "get-url", r or "origin") or git_out(cwd, "remote", "get-url", "origin")
    return ORIGIN_MARKER in url.lower()


def current_branch(cwd) -> str:
    return git_out(cwd, "rev-parse", "--abbrev-ref", "HEAD")


def default_dest(cwd) -> str:
    """Where a push with no refspec goes: @{push}, then @{upstream}, then the branch's own name."""
    for spec in ("@{push}", "@{upstream}"):
        full = git_out(cwd, "rev-parse", "--abbrev-ref", spec)
        if full:
            return full.split("/", 1)[-1] if "/" in full else full
    return current_branch(cwd)


def dest_branch(ref: str, cwd) -> str:
    """The branch a refspec's destination names. A bare name or HEAD pushes under the same name."""
    ref = unquote(ref).lstrip("+").rstrip(")").strip("'\"")
    if ":" in ref:
        dest = ref.split(":", 1)[1]
    else:
        dest = ref
    dest = unquote(dest).removeprefix("refs/heads/")
    if dest in ("HEAD", "@"):
        return current_branch(cwd)
    return dest


def parse_git(toks: list[str], cwd):
    """(subcommand, args, effective cwd) for a git command line, honouring -C and -c; or None."""
    i = 0
    while i < len(toks) and (re.match(r"^\w+=", toks[i]) or base(toks[i]) in ("env", "command", "exec", "sudo")):
        i += 1
    if i >= len(toks) or base(toks[i]) != "git":
        return None
    i += 1
    while i < len(toks):
        t = unquote(toks[i])
        if t == "-C" and i + 1 < len(toks):
            cwd = fix_path(toks[i + 1], cwd)
            i += 2
        elif t in ("-c", "--exec-path", "--namespace") and i + 1 < len(toks):
            i += 2
        elif t.startswith("-"):
            if t.startswith("--git-dir=") or t.startswith("--work-tree="):
                pass
            i += 1
        else:
            return t, [unquote(a) for a in toks[i + 1:]], cwd
    return None


def push_target(args: list[str], cwd) -> str | None:
    """The protected branch this push would update, or None. cwd is the effective repo directory."""
    repo = None
    positional, i = [], 0
    while i < len(args):
        a = args[i]
        if a in ("--all", "--mirror"):
            return a if is_our_repo(cwd, repo or "origin") else None
        if a.startswith("--repo="):
            repo = a.split("=", 1)[1]
        elif a in PUSH_VALUE_OPTS and i + 1 < len(args):
            if a == "--repo":
                repo = args[i + 1]
            i += 1
        elif a.startswith("-") and a != "-":
            pass
        else:
            positional.append(a)
        i += 1
    if repo is None and positional:
        repo, positional = positional[0], positional[1:]
    if not is_our_repo(cwd, repo or "origin"):
        return None
    if not positional:
        dest = default_dest(cwd)
        return dest if dest in PROTECTED else None
    for r in positional:
        b = dest_branch(r, cwd)
        if b in PROTECTED:
            return b
    return None


def is_ship(toks: list[str]) -> bool:
    return any(unquote(t).replace("\\", "/").endswith("tools/ship.py") or unquote(t) == "ship.py" for t in toks[:5])


def deploy_call(toks: list[str]) -> bool:
    low = [unquote(t).replace("\\", "/") for t in toks]
    direct = any(t.endswith("tools/deploy.py") or t == "deploy.py" for t in low[:5])
    module = "-m" in low[:4] and any(t in ("tools.deploy", "deploy") for t in low[:5])
    if not (direct or module):
        return False
    return not any(a in ("--lock-status", "--help", "-h") for a in low)


def shell_payload(toks: list[str]) -> str | None:
    """The command string a shell wrapper runs (pwsh -Command ..., bash -c '...', cmd /c ...), or None."""
    if not toks:
        return None
    flags = SHELLS.get(base(toks[0]))
    if not flags:
        return None
    for i, t in enumerate(toks[1:], 1):
        if unquote(t).lower() in flags:
            return " ".join(unquote(x) for x in toks[i + 1:])
    return None


def check(command: str, cwd=None, _depth: int = 0) -> str | None:
    """None to allow, or the reason to block."""
    cwd = cwd or os.getcwd()
    for seg in split_segments(command):
        toks = tokens(seg)
        if not toks:
            continue
        if base(toks[0]) in ("cd", "set-location", "sl", "pushd", "chdir") and len(toks) > 1:
            args = [t for t in toks[1:] if not unquote(t).startswith("-") or unquote(t).lower() in ("-path", "-literalpath")]
            args = [t for t in args if unquote(t).lower() not in ("-path", "-literalpath")]
            if args:
                cwd = fix_path(args[0], cwd)
            continue
        if is_ship(toks):
            continue
        inner = shell_payload(toks)
        if inner is not None and _depth < MAX_DEPTH:
            why = check(inner, cwd, _depth + 1)
            if why:
                return why
            continue
        parsed = parse_git(toks, cwd)
        if parsed and parsed[0] == "push":
            b = push_target(parsed[1], parsed[2])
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
