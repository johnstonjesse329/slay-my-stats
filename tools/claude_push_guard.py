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

Pushes in other repos are allowed. When the push destination can't be worked out in our repo, it blocks.
Never set PUSH_GUARD_ORIGIN in settings env: it exists for tests, and pointing it elsewhere switches the guard off. A guard failure (bad input, a crash) is allowed with a stderr warning,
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


def config_values(cwd, key: str) -> list[str]:
    out = git_out(cwd, "config", "--get-all", key)
    return [x.strip() for x in out.splitlines() if x.strip()]


def short_branch(full: str) -> str:
    return full.split("/", 1)[-1] if "/" in full else full


def implicit_dests(cwd, remote: str) -> list[str] | None:
    """The branches a push with no refspec updates, the way git decides: remote.<name>.push first, then
    push.default (simple by default) with @{push} and @{upstream}. None means it can't be worked out."""
    dests: list[str] = []
    cur = current_branch(cwd)
    for spec in config_values(cwd, f"remote.{remote or 'origin'}.push"):
        if "*" in spec or spec.lstrip("+") == ":":  # a pattern or matching spec can reach main/gamma: fail closed
            return None
        else:
            dests.append(dest_branch(spec, cwd))
    if dests:
        return dests
    mode = (git_out(cwd, "config", "push.default") or "simple").lower()
    if mode == "nothing":
        return []
    if not cur or cur == "HEAD":  # detached or not a branch: nothing says where it goes
        return None
    if mode == "current":
        return [cur]
    if mode == "matching":
        return [cur] + [b for b in PROTECTED if git_out(cwd, "rev-parse", "--verify", "--quiet", f"refs/heads/{b}")]
    for spec in ("@{push}", "@{upstream}"):
        full = git_out(cwd, "rev-parse", "--abbrev-ref", spec)
        if full:
            return [short_branch(full)]
    if mode in ("upstream", "tracking"):
        return None  # git would refuse without an upstream; fail closed rather than guess
    return [cur]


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
        dests = implicit_dests(cwd, repo or "origin")
        if dests is None:
            return "(unresolved: the push destination can't be worked out)"
        return next((d for d in dests if d in PROTECTED), None)
    for r in positional:
        if "*" in r or unquote(r).lstrip("+") == ":":  # pattern or matching refspec: can reach main/gamma
            return "(wildcard: a pattern refspec can update a protected branch)"
        b = dest_branch(r, cwd)
        if b in PROTECTED:
            return b
    return None


PY_NAME = re.compile(r"^(python(\d+(\.\d+)?)?|pythonw|py)$")
PY_LAUNCHER_OPT = re.compile(r"^-(\d+(\.\d+)?(-\d+)?|V:\S+)$")
PY_FLAGS = ("-u", "-B", "-O", "-OO", "-I", "-E", "-s", "-S", "-q", "-v", "-b", "-d", "-i")
PY_FLAGS_WITH_VALUE = ("-X", "-W")


def python_target(toks: list[str]) -> tuple[str, str] | None:
    """("script", path) or ("module", name) when toks (after wrappers) is a Python interpreter
    invocation (python/python3/py or a path ending python.exe), else None. Launcher options
    (-3, -3.12) and interpreter flags (-u, -X opt, -I, -B, -O) before the target are skipped."""
    toks = strip_prefix(toks)
    if not toks or not PY_NAME.match(base(toks[0])):
        return None
    i = 1
    while i < len(toks):
        t = unquote(toks[i])
        if t == "-m" and i + 1 < len(toks):
            return "module", unquote(toks[i + 1])
        if t in PY_FLAGS or PY_LAUNCHER_OPT.match(t):
            i += 1
        elif t in PY_FLAGS_WITH_VALUE:
            i += 2
        elif t.startswith("-"):
            return None
        else:
            return "script", t.replace("\\", "/")
    return None


def is_ship(toks: list[str]) -> bool:
    """Only an interpreter running tools/ship.py (or ship.py) counts as the ship wrapper."""
    tgt = python_target(toks)
    return bool(tgt and tgt[0] == "script" and (tgt[1].endswith("tools/ship.py") or tgt[1] == "ship.py"))


def deploy_call(toks: list[str]) -> bool:
    tgt = python_target(toks)
    if not tgt:
        return False
    kind, name = tgt
    if kind == "script":
        hit = name.endswith("tools/deploy.py") or name == "deploy.py"
    else:
        hit = name in ("tools.deploy", "deploy")
    if not hit:
        return False
    return not any(unquote(a) in ("--lock-status", "--help", "-h") for a in toks)


WRAPPERS = ("env", "command", "exec", "sudo", "nohup", "time", "call", "start")


def strip_prefix(toks: list[str]) -> list[str]:
    """Drop what runs a command without being it: VAR=x assignments, `env [-i] [-u N]`, sudo, `&`."""
    i = 0
    while i < len(toks):
        t = unquote(toks[i])
        if re.match(r"^\w+=", t) or t == "&" or t == ".":
            i += 1
        elif base(t) in WRAPPERS:
            i += 1
            while i < len(toks) and unquote(toks[i]).startswith("-"):
                i += 2 if unquote(toks[i]) in ("-u", "-C", "-S", "-g") else 1
        else:
            break
    return toks[i:]


def shell_payload(toks: list[str]) -> str | None:
    """The command string a shell wrapper runs (pwsh -NoProfile -Command ..., bash -lc '...', sh -ec ...,
    cmd /c ...), or None. -c may follow other flags, and in a POSIX shell sit in a cluster (-lc, -xec)."""
    toks = strip_prefix(toks)
    if not toks:
        return None
    name = base(toks[0])
    for i, t in enumerate(toks[1:], 1):
        u = unquote(t)
        if name in ("bash", "sh", "zsh", "dash", "ksh"):
            if re.match(r"^-[A-Za-z]*c[A-Za-z]*$", u) and i + 1 < len(toks):
                return unquote(toks[i + 1])
        elif name in ("pwsh", "powershell"):
            low = u.lower()
            if len(low) > 1 and low[0] in "-/" and "command".startswith(low[1:]):
                return " ".join(unquote(x) for x in toks[i + 1:])
            if len(low) > 2 and low[0] in "-/" and low[1] == "e" and "encodedcommand".startswith(low[1:]) and i + 1 < len(toks):
                try:
                    import base64
                    return base64.b64decode(unquote(toks[i + 1])).decode("utf-16-le")
                except Exception:  # noqa: BLE001
                    return None
        elif name == "cmd":
            if u.lower() in ("/c", "/k"):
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
        toks = strip_prefix(toks) or toks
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
