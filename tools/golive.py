#!/usr/bin/env python
"""Ship straight to live. There is no test site, queue or approval.

    infra\\.venv\\Scripts\\python.exe tools/golive.py <branch>...
    infra\\.venv\\Scripts\\python.exe tools/golive.py undo

A release merges the pushed branches onto origin/main (in ../<repo>-release), pushes main, has tools/deploy.py build
and deploy that commit live, then asks live whether uploads answer and pages load, and opens the touched pages in a browser
(tools/page_check.py). It then starts tools/upload_watch.py, which watches for a real mod and website upload. Broken uploads put the previous version back by itself; a broken page is only reported. It stops only on a merge conflict, a refused push, or a build
or AWS failure. `undo` puts back what was live before the last release. Putting back is a new commit on main with the
old files, so a branch taken out this way needs that commit reverted to go in again.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
# deploy.py --live-check: 0 fine, 4 a page, 5 the check could not run; anything else counts as uploads broken
PAGE_BROKEN, UNCHECKED = 4, 5


class Stop(Exception):
    pass


def git(repo, *args, env=None) -> str:
    p = subprocess.run(["git", *args], cwd=repo, env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})},
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode:
        raise Stop(f"git {' '.join(args)}: {(p.stderr or p.stdout).strip()[-600:]}")
    return p.stdout.strip()


class Live:
    def __init__(self, repo: Path = REPO, say=print):
        self.repo, self.say, self.times = Path(repo), say, []
        common = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))
        self.main_dir, self.record = common.parent, common / "golive-last.json"
        self.wt = self.main_dir.parent / f"{self.main_dir.name}-release"
        venv = self.main_dir / "infra" / ".venv"
        self.py = next((str(p) for p in (venv / "Scripts" / "python.exe", venv / "bin" / "python") if p.is_file()),
                       sys.executable)

    # ---- the outside world (the tests replace these) ----
    def live_commit(self) -> str:
        import whats_at
        return whats_at.read_stamp("prod")["commit"]

    def deploy_py(self, *args) -> int:
        env = {**os.environ, "DEPLOY_YES": "prod", "DEPLOY_NONINTERACTIVE": "1", "SHIP_ORCHESTRATED": "1",
               "PYTHONUNBUFFERED": "1"}
        import ship
        ship.default_aws_profile(env)   # the profile live deploys have always used
        return subprocess.run([self.py, str(self.wt / "tools" / "deploy.py"), *args], cwd=self.wt, env=env,
                              stdin=subprocess.DEVNULL).returncode

    def page_check(self, before: str, sha: str) -> int:
        """tools/page_check.py on live, for the pages this release's files touch."""
        return subprocess.run([self.py, str(self.wt / "tools" / "page_check.py"), "--live", "--range", f"{before}..{sha}"],
                              cwd=self.wt, stdin=subprocess.DEVNULL, timeout=120).returncode

    def watch_status(self) -> list[str]:
        import upload_watch
        return upload_watch.status_lines(upload_watch.folder(self.main_dir))

    def watch_start(self, sha: str) -> str:
        """tools/upload_watch.py: a process of its own that looks for real uploads of this release."""
        import upload_watch
        return upload_watch.start(sha, upload_watch.folder(self.main_dir), python=self.py)

    # ---- the upload watch: it only reports, so nothing here changes a release or its exit code ----
    def say_watch(self) -> None:
        try:
            for line in self.watch_status():
                self.say(f"golive: {line}")
        except (Exception, KeyboardInterrupt) as e:  # noqa: BLE001
            self.say(f"golive: the last upload watch could not be read ({type(e).__name__}).")

    def start_watch(self, sha: str) -> None:
        try:
            self.say(f"golive: {self.watch_start(sha)}")
        except (Exception, KeyboardInterrupt) as e:  # noqa: BLE001
            self.say(f"golive: the upload watch did not start ({type(e).__name__}).")

    # ---- steps ----
    def step(self, name: str, fn):
        start = time.monotonic()
        self.say(f"golive: {name}...")
        try:
            return fn()
        finally:
            self.times.append((name, (time.monotonic() - start) / 60))

    def prepare(self) -> None:
        git(self.repo, "fetch", "-q", "origin")
        if not self.wt.exists():
            git(self.repo, "worktree", "add", "-q", "--detach", str(self.wt), "origin/main")
        if git(self.wt, "status", "--porcelain", "--untracked-files=no"):
            raise Stop(f"{self.wt} has uncommitted changes.")
        git(self.wt, "checkout", "-q", "--detach", "origin/main")

    def merge(self, branches: list) -> str:
        self.prepare()
        for b in branches:
            try:
                git(self.wt, "merge", "--no-ff", "--no-edit", "-m", f"Merge {b} into main", f"origin/{b}")
            except Stop as e:
                try:
                    git(self.wt, "merge", "--abort")
                except Stop:
                    pass
                raise Stop(f"{b} does not merge; nothing was pushed or deployed. {e}")
        return git(self.wt, "rev-parse", "HEAD")

    def push(self, sha: str) -> None:
        # SKIP_DEPLOY keeps the hook's secret and history checks and skips its deploy validation
        git(self.wt, "push", "origin", f"{sha}:refs/heads/main", env={"SKIP_DEPLOY": "1"})

    def check(self) -> int:
        return self.deploy_py("--live-check")

    def put_back(self, before: str) -> bool:
        """Deploy `before`'s files again, as a new commit on main so the next release does not bring the change back.
        True when live then answers uploads."""
        sha = before
        try:
            self.prepare()
            sha = git(self.wt, "commit-tree", f"{before}^{{tree}}", "-p", "origin/main", "-m",
                      f"Undo: back to {before[:7]}")
            self.push(sha)
        except Stop as e:
            self.say(f"golive: main was not updated ({e}); deploying {before[:7]} anyway.")
            sha = before
        self.put_sha = sha
        rc = self.deploy_py("--stage", "prod", "--ref", sha, "--rollback")
        return self.check() in (0, PAGE_BROKEN) and rc == 0

    def release(self, branches: list) -> int:
        self.say_watch()
        sha = self.step("merge", lambda: self.merge(branches))
        if sha == git(self.repo, "rev-parse", "origin/main"):
            self.say("golive: nothing new on those branches; deploying main again.")
        last = json.loads(self.record.read_text(encoding="utf-8")) if self.record.is_file() else {}
        try:
            before = self.live_commit()
        except Exception as e:  # noqa: BLE001
            before = last.get("tip") or git(self.repo, "rev-parse", "origin/main")
            self.say(f"golive: live's version could not be read ({e}); undo would go to {before[:7]}.")
        if last and (sha == last["tip"] or before == sha):   # the same release again: keep what was before it
            before = last["before"]
        self.step("push", lambda: self.push(sha))
        # recorded only once pushed, so a refused push leaves the last release's undo
        self.record.write_text(json.dumps({"before": before, "tip": sha, "branches": branches}), encoding="utf-8")
        # --allow-unfinished-rebuild: a rebuild an earlier deploy left half done is finished, not refused
        rc = self.step("build and deploy", lambda: self.deploy_py(
            "--stage", "prod", "--ref", sha, "--shipped", "--allow-unfinished-rebuild"))
        if rc and sha != before and self.served_or("") == before:
            self.say(f"golive: the deploy failed (exit {rc}) and live still serves {before[:7]}: nothing to put back. "
                     "main has the change; fix the cause and run the same command again.")
            return 1
        checked = self.step("live check", self.check)
        if checked not in (0, PAGE_BROKEN, UNCHECKED):
            ok = self.step("put back", lambda: self.put_back(before))
            self.say(f"golive: UPLOADS WERE BROKEN with {sha[:7]}. " +
                     (f"{before[:7]} is back and uploads answer." if ok else
                      f"PUTTING {before[:7]} BACK FAILED: uploads may still be broken."))
            if ok:
                self.start_watch(self.put_sha)
            return 1
        if rc:
            self.say(f"golive: the deploy did not finish (exit {rc}); uploads answer. Run the same command again.")
            if self.served_or("") == sha:
                self.start_watch(sha)
            return 1
        served = self.served_or("")
        if served != sha:
            self.say(f"golive: live serves {served[:7] or 'an unreadable version'}, not {sha[:7]}. Run it again.")
            return 1
        self.say(f"golive: LIVE {sha[:7]} ({', '.join(branches) or 'main'}). Before it: {before[:7]}.")
        if checked == UNCHECKED:
            self.say("golive: UPLOADS AND PAGES WERE NOT CHECKED (the check could not run). Nothing was undone.")
        elif checked:
            self.say("golive: a PAGE CHECK FAILED on live. Nothing was undone. To take it out: tools/golive.py undo")
        try:   # it only reports: nothing here changes the release or its exit code
            rc = self.step("page check", lambda: self.page_check(before, sha))
        except (Exception, KeyboardInterrupt) as e:  # noqa: BLE001 -- the release is already live
            self.say(f"golive: the page check did not finish ({type(e).__name__}).")
            rc = 2
        if rc == 1:
            self.say("golive: the BROWSER PAGE CHECK found problems on live, listed above. Nothing was undone. "
                     "To take it out: tools/golive.py undo")
        elif rc:
            self.say("golive: the browser page check could not run. Nothing was undone.")
        self.start_watch(sha)
        return 0

    def served_or(self, other: str) -> str:
        try:
            return self.live_commit()
        except Exception:  # noqa: BLE001
            return other

    def undo(self) -> int:
        if not self.record.is_file():
            raise Stop("no release is recorded, so there is nothing to undo.")
        before = json.loads(self.record.read_text(encoding="utf-8"))["before"]
        ok = self.step("put back", lambda: self.put_back(before))
        self.say(f"golive: {before[:7]} is back." if ok else f"golive: putting {before[:7]} back FAILED.")
        if ok:
            self.start_watch(self.put_sha)
        return 0 if ok else 1

    def main(self, args: list) -> int:
        try:
            return self.undo() if args == ["undo"] else self.release(args)
        except Stop as e:
            self.say(f"golive: STOPPED. {e}")
            return 1
        finally:
            self.say("golive: minutes: " + ", ".join(f"{n} {m:.1f}" for n, m in self.times) +
                     f"; total {sum(m for _, m in self.times):.1f}")


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0].startswith("-"):
        print(__doc__)
        return 0 if args[:1] in (["-h"], ["--help"]) else 2
    sys.path.insert(0, str(HERE))
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace", line_buffering=True)
    import detach
    if not detach.inside():   # a killed shell must not stop a deploy half way
        return detach.run(REPO, "golive", [sys.executable, str(Path(__file__).resolve()), *args], args, cwd=REPO,
                          about="head")
    return Live().main(args)


if __name__ == "__main__":
    sys.exit(main())
