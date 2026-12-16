"""
whats_at.py -- What does the remote, or the live site, hold right now?

Local branches are not updated by `git fetch`, and `origin/*` is only as fresh as the last fetch, so a
"is X shipped?" answer read from either can be stale. This tool answers from a ref fetched at the
moment of asking, pins the one commit that fetch returned, and runs every check against that commit.
When it cannot fetch, it says so and stops; it never falls back to a cached or local ref.

    python tools/whats_at.py <branch> [--has PATH ...] [--grep PATTERN]
    python tools/whats_at.py live [--stage prod|gamma]

<branch> form: runs `git fetch --no-tags origin refs/heads/<branch>` (that branch only, no pruning),
reads the commit from FETCH_HEAD (not from refs/remotes, which a fetch elsewhere can move), and prints

    origin/<branch> at <full sha> (fetched <UTC time>)

  --has PATH      one line per path: present or absent at that commit (repeatable)
  --grep PATTERN  `git grep -n PATTERN` at that commit, first 50 lines

live form: reads build.json (written by tools/deploy.py into every deployed site root: commit, deploy
time, stage, dirty) from the stage's site with a cache-busting query string, and prints

    <stage> serves <sha> (deployed <time>, read <UTC now>)

then how that commit relates to a freshly fetched origin/main: equal, N commits behind, ahead of
or diverged from it, or a commit this clone does not have. Default stage is prod
(slay-my-stats.com). Gamma sits behind the Steam login gate: the session cookie is minted in memory
from infra/cdk.context.json in the main checkout, the same way tools/deploy.py's site smoke check does,
and is never printed; without that file the answer is UNVERIFIED.

Exit codes: 0 verified, 3 UNVERIFIED (the reason is printed on stdout after `UNVERIFIED: `), 2 usage error.
Run it inside any clone or worktree of the repo; only the `origin` remote is read.
"""
import argparse
import datetime
import hashlib
import hmac
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SITES = {"prod": "https://slay-my-stats.com", "gamma": "https://gamma.slay-my-stats.com"}
URL_ENV = "WHATS_AT_URL"   # testing: the full build.json URL, replacing the stage's site
GREP_LINES = 50
GIT_TIMEOUT = 120


class Unverified(Exception):
    pass


def utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def failure_reason(r: subprocess.CompletedProcess, limit: int = 200) -> str:
    """The first `fatal:` line of git's output, else its first non-empty line, cut to `limit` characters."""
    lines = [ln.strip() for ln in (r.stderr or r.stdout or "").splitlines() if ln.strip()]
    line = next((ln for ln in lines if ln.startswith("fatal:")), lines[0] if lines else f"exit {r.returncode}")
    return line if len(line) <= limit else line[:limit - 3] + "..."


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        r = subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           stdin=subprocess.DEVNULL, env=env, timeout=GIT_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Unverified(f"git {args[0]} did not run ({e})")
    if check and r.returncode:
        raise Unverified(f"git {args[0]} failed: {failure_reason(r)}")
    return r


def fetch_branch(branch: str) -> str:
    """Fetch exactly this branch from origin and return the commit it pointed at, read from FETCH_HEAD."""
    git("fetch", "--no-tags", "origin", f"refs/heads/{branch}")
    sha = git("rev-parse", "--verify", "FETCH_HEAD^{commit}").stdout.strip()
    if len(sha) != 40:
        raise Unverified(f"fetch of {branch} returned no commit")
    return sha


def has_path(sha: str, path: str) -> bool:
    return git("cat-file", "-e", f"{sha}:{path}", check=False).returncode == 0


def grep_at(sha: str, pattern: str) -> list[str]:
    r = git("grep", "-n", "-e", pattern, sha, check=False)
    if r.returncode not in (0, 1):
        raise Unverified(f"git grep failed: {(r.stderr or '').strip()}")
    return r.stdout.splitlines()


def branch_report(branch: str, paths: list[str], pattern: str | None) -> int:
    sha = fetch_branch(branch)
    print(f"origin/{branch} at {sha} (fetched {utc_now()})")
    for path in paths:
        print(f"{path}: {'present' if has_path(sha, path) else 'absent'}")
    if pattern is not None:
        lines = grep_at(sha, pattern)
        if not lines:
            print(f"grep {pattern!r}: no matches")
        for line in lines[:GREP_LINES]:
            print(line)
        if len(lines) > GREP_LINES:
            print(f"... {len(lines) - GREP_LINES} more lines not shown")
    return 0


def gamma_cookie() -> str:
    """A short-lived signed gamma session, minted in memory from the main checkout's private config."""
    common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip())
    candidates = [common.parent / "infra" / "cdk.context.json", Path(git("rev-parse", "--show-toplevel").stdout.strip()) / "infra" / "cdk.context.json"]
    for f in candidates:
        if f.is_file():
            try:
                config = json.loads(f.read_text(encoding="utf-8"))
                payload = config["gammaAllowedSteamIds"][0] + "." + str(int(time.time()) + 600)
                return payload + "." + hmac.new(config["gammaSessionSecret"].encode(), payload.encode(), hashlib.sha256).hexdigest()
            except (OSError, ValueError, KeyError, IndexError):
                break
    raise Unverified("gamma is behind the login gate and no readable infra/cdk.context.json provides a session")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def read_stamp(stage: str) -> dict:
    url = os.environ.get(URL_ENV) or f"{SITES[stage]}/build.json"
    headers = {"User-Agent": "whats-at/1", "Cache-Control": "no-cache"}
    if stage == "gamma" and not os.environ.get(URL_ENV):
        headers["Cookie"] = "__Host-gamma=" + gamma_cookie()
    req = urllib.request.Request(f"{url}?t={time.time_ns()}", headers=headers)
    try:
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=30) as r:
            body = r.read()
    except urllib.error.HTTPError as e:
        raise Unverified(f"{url} answered HTTP {e.code}")
    except OSError as e:
        raise Unverified(f"{url} did not answer ({e})")
    try:
        stamp = json.loads(body)
        sha, deployed = stamp["commit"], stamp["deployed"]
    except (ValueError, KeyError, TypeError):
        raise Unverified(f"{url} is not a readable build stamp")
    if not (isinstance(sha, str) and len(sha) == 40 and all(c in "0123456789abcdef" for c in sha)):
        raise Unverified(f"{url} holds no valid commit")
    return {"commit": sha, "deployed": str(deployed), "dirty": bool(stamp.get("dirty"))}


def relation(served: str, main: str) -> str:
    if served == main:
        return "equal to origin/main"
    if git("cat-file", "-e", f"{served}^{{commit}}", check=False).returncode:
        return f"a commit this clone does not have (origin/main is {main[:7]})"
    if git("merge-base", "--is-ancestor", served, main, check=False).returncode == 0:
        n = git("rev-list", "--count", f"{served}..{main}").stdout.strip()
        return f"{n} commits behind origin/main ({main[:7]})"
    if git("merge-base", "--is-ancestor", main, served, check=False).returncode == 0:
        n = git("rev-list", "--count", f"{main}..{served}").stdout.strip()
        return f"{n} commits ahead of origin/main ({main[:7]})"
    return f"diverged from origin/main ({main[:7]})"


def live_report(stage: str) -> int:
    stamp = read_stamp(stage)
    dirty = "; built from a working tree with uncommitted changes" if stamp["dirty"] else ""
    print(f"{stage} serves {stamp['commit']} (deployed {stamp['deployed']}, read {utc_now()}{dirty})")
    main = fetch_branch("main")
    print(f"relation: {relation(stamp['commit'], main)}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="whats_at.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target", help="a branch name on origin, or `live`")
    ap.add_argument("--has", action="append", default=[], metavar="PATH", help="report whether PATH exists at the fetched commit")
    ap.add_argument("--grep", metavar="PATTERN", help="git grep -n PATTERN at the fetched commit")
    ap.add_argument("--stage", choices=sorted(SITES), default="prod", help="with `live`: which site (default prod)")
    args = ap.parse_args(argv)
    try:
        if args.target == "live":
            if args.has or args.grep is not None:
                ap.error("--has and --grep apply to a branch, not `live`")
            return live_report(args.stage)
        return branch_report(args.target, args.has, args.grep)
    except Unverified as e:
        print(f"UNVERIFIED: {e}")
        return 3


if __name__ == "__main__":
    sys.exit(main())
