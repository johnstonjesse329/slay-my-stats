#!/usr/bin/env python
"""What tools/golive.py, tools/deploy.py and the scheduled checks share, and the push guard's installer.

    python tools/ship.py --install-guard

copies tools/claude_push_guard.py to ~/.claude/hooks and merges its hook and env into the parent folder's
.claude/settings.json. Releasing is tools/golive.py."""
import argparse
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
# The command to run to release; deploy.py's pre-push refusal prints it as `use: <this>`.
SHIP_USAGE = "python tools/golive.py <branch>"


def _main_checkout(src: Path) -> Path:
    out = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=src, check=True,
                         stdin=subprocess.DEVNULL, capture_output=True, text=True).stdout.strip()
    return Path(out).parent


def install_guard(home: Path | None = None, settings_dir: Path | None = None, src: Path | None = None) -> str:
    """Copy tools/claude_push_guard.py to <home>/.claude/hooks/ and write <settings_dir>/settings.json from
    tools/claude_settings_parent.json, merging into any file already there (other keys, other hooks and
    env values are kept; an earlier guard entry is updated in place). The template's %USERPROFILE% is
    replaced by the real home, since the hook's shell may not expand it. Defaults: the user's home, and
    the folder that holds the main checkout."""
    import shutil
    home = Path(home) if home else Path.home()
    src = Path(src) if src else REPO
    settings_dir = Path(settings_dir) if settings_dir else _main_checkout(src).parent / ".claude"
    hooks = home / ".claude" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    dest = hooks / "claude_push_guard.py"
    shutil.copyfile(src / "tools" / "claude_push_guard.py", dest)
    tpl = json.loads((src / "tools" / "claude_settings_parent.json").read_text(encoding="utf-8"))
    entry = tpl["hooks"]["PreToolUse"][0]
    command = entry["hooks"][0]["command"].replace("%USERPROFILE%", str(home).replace("\\", "/"))
    entry["hooks"][0]["command"] = command
    target = settings_dir / "settings.json"
    cur = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}
    cur.setdefault("env", {}).update(tpl["env"])
    pre = cur.setdefault("hooks", {}).setdefault("PreToolUse", [])
    for e in pre:
        for h in e.get("hooks", []):
            if "claude_push_guard.py" in h.get("command", ""):
                h["command"] = command
                e["matcher"] = entry["matcher"]  # an older Bash-only entry must not stay blind to PowerShell
                break
        else:
            continue
        break
    else:
        pre.append(entry)
    settings_dir.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(cur, indent=2) + "\n", encoding="utf-8")
    return f"installed the guard at {dest} and its hook and env into {target}"


def guard_status(home: Path | None = None, src: Path | None = None) -> str:
    """'ok', 'stale' (the installed copy differs from tools/claude_push_guard.py) or 'missing'."""
    home = Path(home) if home else Path.home()
    src = Path(src) if src else REPO
    copy = home / ".claude" / "hooks" / "claude_push_guard.py"
    if not copy.exists():
        return "missing"
    # Line endings differ by checkout (core.autocrlf), so compare the text, not the bytes.
    def text(p):
        return p.read_bytes().replace(b"\r\n", b"\n")
    return "ok" if text(copy) == text(src / "tools" / "claude_push_guard.py") else "stale"


DEPLOY_PROFILE = "sms-claude"


def default_aws_profile(env) -> str | None:
    """Set AWS_PROFILE to the deploy profile when no credentials are named, so cdk can resolve the
    account (2026-12-09: a ship run without it failed 54 s into cdk diff). Returns what it set."""
    if env.get("AWS_PROFILE") or env.get("AWS_ACCESS_KEY_ID"):
        return None
    env["AWS_PROFILE"] = DEPLOY_PROFILE
    return DEPLOY_PROFILE


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Install the Claude push guard.", epilog=f"use: {SHIP_USAGE}")
    ap.add_argument("--install-guard", action="store_true",
                    help="copy the push guard to ~/.claude/hooks and merge its hook and env into the parent folder's .claude/settings.json")
    if not ap.parse_args(argv).install_guard:
        ap.print_help()
        return 2
    print(install_guard())
    return 0


if __name__ == "__main__":
    sys.exit(main())
