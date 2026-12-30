"""tools/release.py (ready queue, merge onto gamma, ship gate) against throwaway git repos with a bare origin.

    python -m unittest tools.test_release      (or: python tools/test_release.py)

No network, no AWS. The throwaway repo has tools/ship.py, so release.py treats it as the site repo.
"""
import atexit
import contextlib
import datetime
import io
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import release  # noqa: E402

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def sh(cwd, *args):
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, env={**os.environ, **GIT_ENV})
    assert p.returncode == 0, f"{args}: {p.stderr}"
    return p.stdout.strip()


_STAMP = itertools.count()


def fast_import(repo, stream):
    p = subprocess.run(["git", "fast-import", "--quiet", "--force"], cwd=repo, input=stream,
                       capture_output=True, env={**os.environ, **GIT_ENV})
    assert p.returncode == 0, p.stderr.decode()
    return p.stdout.decode().strip()


_TEMPLATE = []


def _rmtree(path):
    def onerror(func, p, _exc):
        os.chmod(p, 0o700)
        func(p)
    shutil.rmtree(path, onerror=onerror)


def _build_base(t):
    """The base world: a bare origin and a clone of it holding main and gamma at one commit."""
    origin, work = t / "origin.git", t / "work"
    sh(t, "git", "init", "-q", "--bare", "-b", "main", str(origin))
    sh(t, "git", "clone", "-q", str(origin), str(work))
    # no background gc or maintenance after each fetch, push, commit or merge: each is one more process
    for repo in (origin, work):
        for key, value in (("gc.auto", "0"), ("maintenance.auto", "false"), ("receive.autogc", "false"),
                           ("core.fsync", "none")):
            sh(repo, "git", "config", key, value)
    sh(work, "git", "checkout", "-q", "-b", "main")
    (work / "tools").mkdir()
    (work / "tools" / "ship.py").write_text("")
    (work / "shared.txt").write_text("line1\nline2\nline3\n")
    (work / "ok.py").write_text("x = 1\n")
    sh(work, "git", "add", "-A")
    sh(work, "git", "commit", "-qm", "base")
    sh(work, "git", "push", "-q", "origin", "main")
    sh(work, "git", "branch", "gamma")
    sh(work, "git", "push", "-q", "origin", "gamma")


def _template():
    if not _TEMPLATE:
        d = tempfile.mkdtemp(prefix="smst-release-base-")
        atexit.register(_rmtree, d)
        _build_base(Path(d))
        _TEMPLATE.append(d)
    return _TEMPLATE[0]


class Env(unittest.TestCase):
    REAL_GATE = False   # the prod proof gate (approval file, upload check) is test_release_run.py's

    def setUp(self):
        if not self.REAL_GATE:
            import release_run
            g = mock.patch.object(release_run, "prod_refusal", return_value="")
            g.start()
            self.addCleanup(g.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = self.root = Path(self.tmp.name)
        p = mock.patch.dict(os.environ, GIT_ENV)
        p.start()
        self.addCleanup(p.stop)
        # the entry check's cdk synth is covered by CycleCheck with a mock; never run the real one here
        q = mock.patch.dict(os.environ, {"RELEASE_SKIP_SYNTH": "1"})
        q.start()
        self.addCleanup(q.stop)
        self.origin, self.work = t / "origin.git", t / "work"
        # the base world (bare origin + clone with main and gamma) is built once and copied per test
        shutil.copytree(_template(), t, dirs_exist_ok=True)
        sh(self.work, "git", "remote", "set-url", "origin", str(self.origin))
        self.say = io.StringIO()
        # a repo's git folder never moves, and asking git for it was 4 in 10 of the processes these tests started
        found, common_dir = {}, release.common_dir

        def cached(repo):
            key = str(repo)
            if key not in found:
                found[key] = common_dir(repo)
            return found[key]

        c = mock.patch.object(release, "common_dir", cached)
        c.start()
        self.addCleanup(c.stop)

    def out(self):
        return self.say.getvalue()

    def write(self, name, text, repo=None):
        f = Path(repo or self.work) / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)

    def commit(self, msg):
        sh(self.work, "git", "add", "-A")
        sh(self.work, "git", "commit", "-qm", msg)
        return sh(self.work, "git", "rev-parse", "HEAD")

    def branch(self, name, files, frm="origin/main", push=True):
        """A branch cut from `frm` with one commit per (file, text); pushed unless push=False.

        The commits are written with git fast-import (identical stream into the work clone and, when pushing, into
        the bare origin, so both hold the same objects) instead of an add/commit/push round trip per call."""
        parent = sh(self.work, "git", "rev-parse", f"{frm}^{{commit}}")
        stamp = int(time.time()) + 100 * next(_STAMP)
        commits = b""
        for i, (f, text) in enumerate(files.items()):
            msg, data = f"{name}: {f}".encode(), text.encode()
            commits += (f"commit refs/heads/{name}\nmark :1\ncommitter t <t@t> {stamp + i} +0000\ndata {len(msg)}\n".encode()
                        + msg + ((f"\nfrom {parent}" if not i else "") + f"\nM 100644 inline {f}\ndata {len(data)}\n").encode() + data + b"\n")
        refs = f"reset refs/remotes/origin/{name}\nfrom refs/heads/{name}\n".encode() if push else b""
        # get-mark prints the tip's sha, so it needs no rev-parse of its own
        tip = fast_import(self.work, commits + refs + b"get-mark :1\n")
        if push:
            fast_import(self.origin, commits)
        sh(self.work, "git", "checkout", "-q", "-f", name)
        return tip

    def ready(self, name, **kw):
        return release.cmd_ready(self.work, name, "summary " + name, kw.pop("with_", []), say=self.sayfn, **kw)

    def sayfn(self, msg=""):
        self.say.write(str(msg) + "\n")

    def merge(self, *names, also=()):
        """Merge the named branches; with no names, every ready entry."""
        wt = self.root / "release-wt"
        names = names or [b for b, e in self.state()["entries"].items() if e["state"] == "ready"]
        rc = release.cmd_merge(self.work, wt, say=self.sayfn, branches=names, also=also)
        return rc, wt

    def state(self):
        return release.read_state(self.work)

    def rel(self):
        return self.state()["release"]


class ReadyRecord(Env):
    """What `ready` leaves for the status feed (tools/progress.py)."""

    def setUp(self):
        super().setUp()
        self.folder = self.root / "progress"
        p = mock.patch.dict(os.environ, {"SMS_PROGRESS_DIR": str(self.folder)})
        p.start()
        self.addCleanup(p.stop)
        self.branch("a", {"a.txt": "a"})

    def record(self):
        (path,) = self.folder.glob("ready-*.json")
        return json.loads(path.read_text(encoding="utf-8"))

    def test_green(self):
        self.assertEqual(self.ready("a"), 0)
        r = self.record()
        self.assertEqual((r["verdict"], r["branch"], r["summary"]), ("green", "a", "summary a"))
        self.assertLessEqual({"looking at the branch", "joining the queue"}, set(r["steps"]))

    def test_refused(self):
        with self.assertRaises(release.Refused) as cm:
            release.cmd_ready(self.work, "a", "", [], say=self.sayfn)
        self.assertEqual((self.record()["verdict"], self.record()["detail"]), ("failed", str(cm.exception)))

    def test_a_refusal_with_bullets_names_the_first(self):
        why = "the spec fails on the branch's own build:\n  - /runs: no table\n  - /cards: empty\n  screenshots: x"
        with mock.patch.object(release, "check_clean", side_effect=release.Refused(why)), \
                self.assertRaises(release.Refused):
            self.ready("a")
        self.assertEqual(self.record()["detail"], "the spec fails on the branch's own build: /runs: no table")
        self.assertEqual(len(release._why(release.Refused("a:\n  - " + "b" * 300))), 200)

    def test_crash_and_ctrl_c(self):
        for error, verdict in ((RuntimeError("boom"), "stopped"), (KeyboardInterrupt(), "interrupted")):
            shutil.rmtree(self.folder, ignore_errors=True)
            with mock.patch.object(release, "check_clean", side_effect=error), self.assertRaises(type(error)):
                self.ready("a")
            self.assertEqual(self.record()["verdict"], verdict)

    def test_without_the_progress_module(self):
        with mock.patch.dict(sys.modules, {"progress": None}):
            self.assertEqual(self.ready("a"), 0)
        self.assertFalse(self.folder.exists())
        self.assertEqual(self.state()["entries"]["a"]["state"], "ready")


class ReadyBase(Env):
    """Helpers shared by the Ready classes (split only so each shard stays short)."""

    def fix_command(self):
        """The `git rebase --onto ...` command the refusal prints."""
        with self.assertRaises(release.Refused) as cm:
            self.ready(self._fix_branch)
        m = re.search(r"`(git rebase --onto [^`]+)`", str(cm.exception))
        self.assertIsNotNone(m, str(cm.exception))
        self.assertIn("git push --force-with-lease", str(cm.exception))
        return m[1].split()

    def run_fix_and_ready(self, cmd):
        sh(self.work, "git", "checkout", "-q", self._fix_branch)
        sh(self.work, *cmd)
        sh(self.work, "git", "push", "-q", "-f", "origin", self._fix_branch)
        own = sh(self.work, "git", "log", "--format=%s", "origin/main.." + self._fix_branch).splitlines()
        self.ready(self._fix_branch)   # no longer refused
        return own

    def combined(self, with_merge="a"):
        self.branch("a", {"a.txt": "a"})
        self.branch("b", {"b.txt": "b"})
        self.branch("combo", {"c.txt": "c"})
        sh(self.work, "git", "merge", "-q", "--no-ff", "-m", "Merge " + with_merge, "origin/" + with_merge)
        sh(self.work, "git", "push", "-q", "-f", "origin", "combo")


class ChangedFiles(Env):
    def test_only_two_full_shas_are_kept(self):
        base = sh(self.work, "git", "rev-parse", "origin/main")
        first = self.branch("a", {"a.txt": "a"}, push=False)
        self.assertEqual(release.changed_files(self.work, base, "refs/heads/a"), ["a.txt"])
        self.assertEqual(release.changed_files(self.work, base, first), ["a.txt"])
        self.branch("a", {"b.txt": "b"}, frm="a", push=False)
        self.assertEqual(release.changed_files(self.work, base, "refs/heads/a"), ["a.txt", "b.txt"])
        with mock.patch.object(release, "git", side_effect=AssertionError("asked git again")):
            self.assertEqual(release.changed_files(self.work, base, first), ["a.txt"])


class DataVersions(Env):
    def test_ready_refuses_a_version_lower_than_mains(self):
        path = "infra/lambda/ingest/handler.py"
        sh(self.work, "git", "checkout", "-q", "-B", "main", "origin/main")
        self.write(path, "DERIVATION_VERSION = 6\n")
        self.commit("six")
        sh(self.work, "git", "push", "-q", "origin", "main")
        self.branch("older", {path: "DERIVATION_VERSION = 5\n"})
        with self.assertRaisesRegex(release.Refused, "DERIVATION_VERSION 5, lower than"):
            self.ready("older")
        self.branch("newer", {path: "DERIVATION_VERSION = 7\n"})
        self.assertEqual(self.ready("newer"), 0)


class ReadyA(ReadyBase):
    def test_pushes_local_only_branch(self):
        sha = self.branch("feat", {"f.txt": "f"}, push=False)
        self.ready("feat")
        self.assertEqual(self.state()["entries"]["feat"]["sha"], sha)
        self.assertEqual(sh(self.work, "git", "ls-remote", "origin", "refs/heads/feat").split()[0], sha)
        self.assertTrue(sh(self.work, "git", "config", "branch.feat.remote") == "origin")

    def test_refuses_branch_that_exists_nowhere(self):
        with self.assertRaisesRegex(release.Refused, "neither locally nor on origin"):
            self.ready("ghost")
        self.assertEqual(self.state()["entries"], {})

    def test_push_failure_refuses_with_git_message(self):
        self.branch("feat", {"f.txt": "f"}, push=False)
        sh(self.work, "git", "remote", "set-url", "origin", str(self.root / "missing.git"))
        with self.assertRaisesRegex(release.Refused, "push of feat failed"):
            self.ready("feat")
        self.assertEqual(self.state()["entries"], {})

    def test_pushes_local_commits_origin_lacks_fast_forward(self):
        self.branch("feat", {"f.txt": "f"})
        self.write("g.txt", "g")
        sha2 = self.commit("more")
        self.ready("feat")
        self.assertEqual(self.state()["entries"]["feat"]["sha"], sha2)
        self.assertEqual(sh(self.work, "git", "ls-remote", "origin", "refs/heads/feat").split()[0], sha2)

    def test_refuses_diverged_local_branch_without_force(self):
        self.branch("feat", {"f.txt": "f"})
        remote = sh(self.work, "git", "ls-remote", "origin", "refs/heads/feat").split()[0]
        sh(self.work, "git", "reset", "-q", "--hard", "origin/main")
        self.write("other.txt", "o")
        self.commit("diverge")
        with self.assertRaisesRegex(release.Refused, "diverged"):
            self.ready("feat")
        self.assertEqual(sh(self.work, "git", "ls-remote", "origin", "refs/heads/feat").split()[0], remote)

    def test_pins_pushed_sha_and_rerun_updates_it(self):
        sha = self.branch("feat", {"f.txt": "f"})
        self.ready("feat")
        self.assertEqual(self.state()["entries"]["feat"]["sha"], sha)
        sha2 = self.branch("feat", {"f.txt": "f", "g.txt": "g"})
        self.ready("feat")
        self.assertEqual(self.state()["entries"]["feat"]["sha"], sha2)

    def test_refuses_a_branch_built_on_another_queued_branch_and_accepts_with(self):
        self.branch("a", {"a.txt": "a"})
        self.ready("a")
        self.branch("b", {"b.txt": "b"}, frm="origin/a")
        with self.assertRaisesRegex(release.Refused, "--with a"):
            self.ready("b")
        self.ready("b", with_=["a"])
        e = self.state()["entries"]
        self.assertEqual(e["b"]["with"], ["a"])
        rc, wt = self.merge()
        self.assertEqual(rc, 0, self.out())
        self.assertEqual(set(self.rel()["members"]), {"a", "b"})

    def test_refuses_a_branch_containing_a_gamma_merge(self):
        self.branch("old", {"old.txt": "o"})
        sh(self.work, "git", "checkout", "-q", "-B", "gamma", "origin/gamma")
        sh(self.work, "git", "merge", "-q", "--no-ff", "-m", "Merge old into gamma", "origin/old")
        sh(self.work, "git", "push", "-q", "origin", "gamma")
        self.branch("fromgamma", {"new.txt": "n"}, frm="origin/gamma")
        with self.assertRaisesRegex(release.Refused, "gamma|merge"):
            self.ready("fromgamma")

    def test_refusal_prints_a_rebase_that_drops_a_gamma_cut(self):
        self.branch("old", {"old.txt": "o"})
        sh(self.work, "git", "checkout", "-q", "-B", "gamma", "origin/gamma")
        sh(self.work, "git", "merge", "-q", "--no-ff", "-m", "Merge old into gamma", "origin/old")
        sh(self.work, "git", "push", "-q", "origin", "gamma")
        self._fix_branch = "fromgamma"
        self.branch("fromgamma", {"new.txt": "n", "new2.txt": "n2"}, frm="origin/gamma")
        cmd = self.fix_command()
        self.assertEqual(cmd[:4], ["git", "rebase", "--onto", "origin/main"])
        self.assertEqual(self.run_fix_and_ready(cmd), ["fromgamma: new2.txt", "fromgamma: new.txt"])

    def test_refusal_prints_a_rebase_that_drops_a_merge_of_gamma(self):
        self.branch("old", {"old.txt": "o"})
        sh(self.work, "git", "checkout", "-q", "-B", "gamma", "origin/gamma")
        sh(self.work, "git", "merge", "-q", "--no-ff", "-m", "Merge old into gamma", "origin/old")
        sh(self.work, "git", "push", "-q", "origin", "gamma")
        self._fix_branch = "feat"
        self.branch("feat", {"f1.txt": "1"})
        sh(self.work, "git", "merge", "-q", "--no-ff", "-m", "Merge gamma", "origin/gamma")
        self.write("f2.txt", "2")
        self.commit("feat: f2.txt")
        sh(self.work, "git", "push", "-q", "-f", "origin", "feat")
        cmd = self.fix_command()
        self.assertEqual(self.run_fix_and_ready(cmd), ["feat: f2.txt", "feat: f1.txt"])


class ReadyB(ReadyBase):
    def test_refusal_prints_a_rebase_that_drops_a_merged_branch(self):
        self.branch("a", {"a.txt": "a"})
        self._fix_branch = "c"
        self.branch("c", {"c.txt": "c"})
        sh(self.work, "git", "merge", "-q", "--no-ff", "-m", "Merge a", "origin/a")
        self.write("c2.txt", "c2")
        self.commit("c: c2.txt")
        sh(self.work, "git", "push", "-q", "-f", "origin", "c")
        cmd = self.fix_command()
        self.assertIn(sh(self.work, "git", "rev-parse", "origin/a"), cmd)
        self.assertEqual(self.run_fix_and_ready(cmd), ["c: c2.txt", "c: c.txt"])

    def test_refuses_a_branch_that_merged_another_branch(self):
        self.branch("a", {"a.txt": "a"})
        self.branch("c", {"c.txt": "c"})
        sh(self.work, "git", "merge", "-q", "--no-ff", "-m", "Merge a", "origin/a")
        sh(self.work, "git", "push", "-q", "-f", "origin", "c")
        with self.assertRaisesRegex(release.Refused, "merge"):
            self.ready("c")

    def test_a_merge_of_a_declared_partner_is_accepted_and_the_group_merges(self):
        self.combined("a")
        self.ready("a")
        self.ready("b")
        self.ready("combo", with_=["a", "b"])
        rc, wt = self.merge()
        self.assertEqual(rc, 0, self.out())
        self.assertEqual(set(self.rel()["members"]), {"a", "b", "combo"})
        self.assertTrue((wt / "a.txt").exists() and (wt / "b.txt").exists() and (wt / "c.txt").exists())

    def test_a_merge_of_an_undeclared_branch_is_still_refused(self):
        self.combined("a")
        self.ready("b")
        with self.assertRaisesRegex(release.Refused, "merge"):
            self.ready("combo", with_=["b"])

    def test_a_group_where_one_member_contains_the_others_merges_cleanly(self):
        self.combined("a")
        self.ready("combo", with_=["a"])
        self.ready("a", with_=["combo"])
        rc, wt = self.merge()
        self.assertEqual(rc, 0, self.out())
        self.assertEqual(set(self.rel()["members"]), {"a", "combo"})
        self.assertEqual(self.rel()["bounced"], {})

    def test_a_merge_of_main_is_fine(self):
        self.branch("feat", {"f.txt": "f"})
        sh(self.work, "git", "checkout", "-q", "main")
        self.write("later.txt", "l")
        self.commit("main moves")
        sh(self.work, "git", "push", "-q", "origin", "main")
        sh(self.work, "git", "checkout", "-q", "feat")
        sh(self.work, "git", "merge", "-q", "--no-ff", "-m", "Merge main", "origin/main")
        sh(self.work, "git", "push", "-q", "origin", "feat")
        self.ready("feat")

    def test_refuses_a_branch_with_no_new_commits(self):
        sh(self.work, "git", "push", "-q", "origin", "main:refs/heads/empty")
        with self.assertRaisesRegex(release.Refused, "nothing to release"):
            self.ready("empty")

    def test_a_held_entry_needs_requeue(self):
        self.branch("a", {"a.txt": "a"})
        self.ready("a")
        release.cmd_set_state(self.work, "a", "held", "maintainer", say=self.sayfn)
        with self.assertRaisesRegex(release.Refused, "requeue"):
            self.ready("a")
        release.cmd_ready(self.work, "a", "", [], say=self.sayfn, requeue=True)
        self.assertEqual(self.state()["entries"]["a"]["state"], "ready")


class ReadyC(ReadyBase):
    def test_re_ready_of_a_member_with_a_new_sha_invalidates(self):
        self.branch("a", {"a.txt": "a"})
        self.ready("a")
        self.assertEqual(self.merge()[0], 0)
        self.assertEqual(self.rel()["state"], "active")
        self.branch("a", {"a.txt": "a", "a2.txt": "a2"})
        self.ready("a")
        self.assertEqual(self.rel()["state"], "invalid")

    def test_re_ready_of_a_member_with_a_changed_with_set_invalidates(self):
        self.branch("a", {"a.txt": "a"})
        self.branch("b", {"b.txt": "b"})
        self.ready("a")
        self.ready("b")
        self.assertEqual(self.merge()[0], 0)
        self.assertEqual(self.rel()["state"], "active")
        self.ready("a", with_=["b"])        # same sha, different --with set
        self.assertEqual(self.rel()["state"], "invalid")
        self.assertIn("--with", self.rel()["invalid_reason"])

    def test_the_same_with_set_again_keeps_the_release(self):
        self.branch("a", {"a.txt": "a"})
        self.ready("a")
        self.assertEqual(self.merge()[0], 0)
        self.ready("a")
        self.assertEqual(self.rel()["state"], "active")

    def test_a_branch_cut_from_pushed_but_unqueued_work_is_refused(self):
        self.branch("a", {"a.txt": "a"})                      # pushed, never queued
        self.branch("b", {"b.txt": "b"}, frm="origin/a")
        with self.assertRaisesRegex(release.Refused, "origin/a also holds.*--with a"):
            self.ready("b")
        self.assertEqual(self.state()["entries"], {})

    def test_the_branch_below_is_fine_when_a_later_branch_was_cut_from_it(self):
        self.branch("b", {"b.txt": "b"})
        self.branch("c", {"c.txt": "c"}, frm="origin/b")      # c is a descendant of b
        self.ready("b")
        self.assertIn("b", self.state()["entries"])

    def test_with_the_other_branch_the_stacked_branch_is_accepted(self):
        self.branch("a", {"a.txt": "a"})
        self.branch("b", {"b.txt": "b"}, frm="origin/a")
        self.ready("b", with_=["a"])

    def test_a_clean_branch_already_merged_into_gamma_is_accepted(self):
        self.branch("old", {"old.txt": "o"})
        sh(self.work, "git", "checkout", "-q", "-B", "gamma", "origin/gamma")
        sh(self.work, "git", "merge", "-q", "--no-ff", "-m", "Merge old into gamma", "origin/old")
        sh(self.work, "git", "push", "-q", "origin", "gamma")
        self.ready("old")
        rc, wt = self.merge()
        self.assertEqual(rc, 0, self.out())

    def test_a_fix_to_a_branch_already_on_gamma_through_a_release_is_accepted(self):
        self.branch("a", {"a.txt": "a"})
        self.ready("a")
        rc, wt = self.merge()
        sh(wt, "git", "push", "-q", "origin", "HEAD:refs/heads/gamma", "-f")
        self.branch("a", {"fix.txt": "fix"}, frm="origin/a")
        self.ready("a")

    def test_a_shared_commit_below_the_other_branchs_tip_is_refused(self):
        self.branch("a", {"a.txt": "a", "a2.txt": "a2"})
        shared = sh(self.work, "git", "rev-parse", "origin/a~1")
        self.branch("b", {"b.txt": "b", "b2.txt": "b2"}, frm="origin/a~1")
        want = rf"b contains 1 commit\(s\) that origin/a also holds \(first: {shared[:7]}\)"
        with self.assertRaisesRegex(release.Refused, want):
            self.ready("b")

    def test_every_chunk_of_commits_is_asked_about(self):
        # unrelated commits, one per branch: skipping any chunk loses that commit's branch, whatever the ids sort to
        shas = {self.branch(name, {f"{name}.txt": name}) for name in ("x", "y", "z")}
        with mock.patch.object(release, "CONTAINS_CHUNK", 1):
            self.assertEqual(release.branches_holding(self.work, shas), ["x", "y", "z"])

    def test_descendant_partner_and_gamma_branches_holding_our_commits_pass(self):
        self.branch("a", {"a.txt": "a"})
        self.branch("b", {"b.txt": "b"}, frm="origin/a")      # shares a's commit: a is named in --with
        self.branch("c", {"c.txt": "c"}, frm="origin/b")      # c is a descendant of b
        # gamma shares a's commit and has its own, so only its name exempts it: it is no descendant of b
        self.branch("gamma", {"g.txt": "g"}, frm="origin/a")
        self.ready("b", with_=["a"])
        self.assertEqual(self.state()["entries"]["b"]["state"], "ready")

    def test_git_calls_do_not_grow_with_unrelated_branches(self):
        self.branch("mine", {"mine.txt": "m"})
        sha = sh(self.work, "git", "rev-parse", "origin/mine")
        base = sh(self.work, "git", "rev-parse", "origin/main")

        def calls():
            data = self.state()   # outside the patch: only foreign_commits' own git calls are counted
            with mock.patch.object(release, "git", wraps=release.git) as git:
                release.foreign_commits(self.work, release.SITE, data, "mine", sha, base, {sha}, set())
            return git.call_count

        before = calls()
        for i in range(5):
            self.branch(f"unrelated{i}", {f"u{i}.txt": "u"})
        self.assertEqual(calls(), before)


class Merge(Env):
    def test_stale_entry_is_skipped_with_a_reason(self):
        self.branch("a", {"a.txt": "a"})
        self.branch("b", {"b.txt": "b"})
        self.ready("a")
        self.ready("b")
        self.branch("a", {"a.txt": "a", "more.txt": "m"})   # moves past the pinned sha
        rc, wt = self.merge()
        self.assertEqual(rc, 1, self.out())
        self.assertEqual(self.rel()["state"], "invalid")
        self.assertEqual(set(self.rel()["members"]), {"b"})
        self.assertIn("stale", self.out())
        self.assertFalse((wt / "a.txt").exists())
        self.assertEqual(self.state()["entries"]["a"]["state"], "ready")   # skipped, not bounced

    def test_a_branch_deleted_on_origin_is_skipped_as_deleted(self):
        self.branch("a", {"a.txt": "a"})
        self.branch("b", {"b.txt": "b"})
        self.ready("a")
        self.ready("b")
        sh(self.work, "git", "push", "-q", "origin", "--delete", "a")
        rc, wt = self.merge()
        self.assertEqual(rc, 1, self.out())
        self.assertEqual(set(self.rel()["members"]), {"b"})
        self.assertIn("deleted on origin", self.out())
        self.assertFalse((wt / "a.txt").exists())

    def test_conflicting_entry_is_bounced_and_leaves_no_files(self):
        self.branch("a", {"shared.txt": "line1\nA\nline3\n", "a.txt": "a"})
        self.branch("b", {"shared.txt": "line1\nB\nline3\n", "b_only.txt": "b"})
        self.ready("a")
        self.ready("b")
        rc, wt = self.merge()
        self.assertEqual(rc, 1, self.out())
        c = self.rel()
        self.assertEqual(c["state"], "invalid")
        self.assertIn("named but did not get in: b", c["invalid_reason"])
        self.assertFalse(release.check_ship(self.work, "gamma", c["tip"])[0])
        self.assertEqual(set(c["members"]), {"a"})
        self.assertIn("merge conflict", c["bounced"]["b"])
        self.assertFalse((wt / "b_only.txt").exists())
        self.assertEqual((wt / "shared.txt").read_text(), "line1\nA\nline3\n")
        self.assertEqual(sh(wt, "git", "status", "--porcelain"), "")
        self.assertEqual(self.state()["entries"]["b"]["state"], "bounced")

    def test_entry_check_failure_resets_to_the_last_accepted_tip(self):
        self.branch("a", {"a.txt": "a"})
        self.branch("b", {"bad.py": "def (:\n", "b_ok.txt": "b"})
        self.ready("a")
        self.ready("b")
        rc, wt = self.merge()
        c = self.rel()
        self.assertEqual((rc, c["state"]), (1, "invalid"))
        self.assertEqual(set(c["members"]), {"a"})
        self.assertIn("entry check failed", c["bounced"]["b"])
        self.assertFalse((wt / "bad.py").exists())
        self.assertFalse((wt / "b_ok.txt").exists())
        self.assertEqual(sh(wt, "git", "rev-parse", "HEAD"), c["tip"])
        self.assertEqual(sh(wt, "git", "rev-parse", "HEAD^1"), c["base"])

    def test_an_unqueued_branch_never_lands_and_a_held_one_drops_off(self):
        self.branch("a", {"a.txt": "a"})
        self.branch("b", {"b.txt": "b"})
        self.branch("c", {"c.txt": "c"})      # pushed, never made ready
        self.ready("a")
        self.ready("b")
        rc, wt = self.merge()
        self.assertEqual(set(self.rel()["members"]), {"a", "b"})
        self.assertFalse((wt / "c.txt").exists())
        first = self.rel()["id"]
        release.cmd_set_state(self.work, "b", "held", "maintainer", say=self.sayfn)
        self.assertEqual(self.rel()["state"], "invalid")
        rc, wt = self.merge()
        c = self.rel()
        self.assertNotEqual(c["id"], first)
        self.assertEqual(set(c["members"]), {"a"})
        self.assertFalse((wt / "b.txt").exists())
        self.assertIn(first, [h["id"] for h in self.state()["history"]])

    def test_waiting_is_recorded_cleared_and_needs_an_active_release(self):
        wait = lambda what: release.cmd_waiting(self.work, what, say=self.sayfn)
        with self.assertRaisesRegex(release.Refused, "no active release"):
            wait("the upload window")
        self.branch("a", {"a.txt": "a"})
        self.ready("a")
        self.merge()
        with self.assertRaisesRegex(release.Refused, "say what"):
            wait("  ")
        wait("the upload window")
        note = self.rel()["waiting_for"]
        self.assertEqual((note["text"], note["tip"]), ("the upload window", self.rel()["tip"]))
        self.assertTrue(note["at"])
        wait(None)
        self.assertNotIn("waiting_for", self.rel())
        with release.queue(self.work) as data:
            data["release"]["approved"] = data["release"]["tip"]
        with self.assertRaisesRegex(release.Refused, "already started shipping"):
            wait("too late")
        release.cmd_set_state(self.work, "a", "dropped", "dropped", say=self.sayfn)
        with self.assertRaisesRegex(release.Refused, "no active release"):
            wait(None)

    def test_drop_of_a_member_invalidates(self):
        self.branch("a", {"a.txt": "a"})
        self.ready("a")
        self.merge()
        release.cmd_set_state(self.work, "a", "dropped", "dropped", say=self.sayfn)
        self.assertEqual(self.rel()["state"], "invalid")

    def test_a_new_merge_supersedes_the_previous_release(self):
        self.branch("a", {"a.txt": "a"})
        self.ready("a")
        self.merge()
        first = self.rel()["id"]
        self.merge()
        self.assertNotEqual(self.rel()["id"], first)
        self.assertEqual(self.state()["history"][-1]["state"], "invalid")
        self.assertIn("superseded", self.state()["history"][-1]["invalid_reason"])

    def test_a_second_merge_while_one_runs_is_refused(self):
        cd = release.common_dir(self.work)
        with release.FileLock(cd / release.SHIPPER_LOCK, wait=0):
            (cd / release.SHIPPER_HOLDER).write_text("pid 1 since then")
            with self.assertRaisesRegex(release.Refused, r"another release merge is running \(holder: pid 1"):
                release.cmd_merge(self.work, self.root / "wt2", say=self.sayfn, branches=["a"])

    def test_the_release_is_a_detached_fast_forward_of_gamma(self):
        sh(self.work, "git", "checkout", "-q", "gamma")
        self.write("g.txt", "g")
        direct = self.commit("already on gamma")
        sh(self.work, "git", "push", "-q", "origin", "gamma")
        self.branch("a", {"a.txt": "a"})
        self.branch("b", {"b.txt": "b"})
        self.ready("a")
        self.ready("b")
        rc, wt = self.merge(also=[direct])
        self.assertEqual(rc, 0, self.out())
        c = self.rel()
        gamma = sh(self.work, "git", "rev-parse", "origin/gamma")
        self.assertEqual(c["base"], gamma)
        self.assertEqual(set(c["members"]), {"a", "b"})
        sh(self.work, "git", "merge-base", "--is-ancestor", gamma, c["tip"])   # fast-forward of gamma
        self.assertTrue((wt / "g.txt").exists())
        self.assertEqual(sh(wt, "git", "branch", "--show-current"), "")        # detached HEAD
        self.assertEqual(sh(self.work, "git", "branch", "--list", "train/*", "release/*"), "")
        self.assertIn(f"Merge a ({c['members']['a'][:7]}) into gamma", sh(wt, "git", "log", "--format=%s", f"{gamma}..HEAD"))
        self.assertIn("worktree", self.out())

    def test_a_second_merge_reuses_the_worktree(self):
        self.branch("a", {"a.txt": "a"})
        self.ready("a")
        self.merge()
        rc, wt = self.merge()
        self.assertEqual(rc, 0, self.out())
        self.assertEqual(sh(wt, "git", "branch", "--show-current"), "")

    def test_an_old_state_file_with_a_candidate_key_is_read_as_release(self):
        self.branch("a", {"a.txt": "a"})
        self.ready("a")
        self.merge()
        f = release.common_dir(self.work) / release.QUEUE_FILE
        data = json.loads(f.read_text())
        data["candidate"] = data.pop("release")
        f.write_text(json.dumps(data))
        s = self.state()
        self.assertNotIn("candidate", s)
        self.assertEqual(s["release"]["state"], "active")
        ok, why = release.check_ship(self.work, "gamma", s["release"]["tip"])
        self.assertTrue(ok, why)

    def test_infra_change_is_flagged_and_next_command_printed(self):
        self.branch("a", {"infra/stack.py": "x = 1\n"})
        self.ready("a")
        self.merge()
        self.assertIn("infra changed: show the maintainer every [-] line", self.out())
        self.assertIn("tools/ship.py gamma", self.out())

    def test_a_release_already_on_gamma_prints_the_commands_for_prod(self):
        self.branch("a", {"a.txt": "a"})
        self.ready("a")
        rc, wt = self.merge("a")
        sh(wt, "git", "push", "-q", "origin", "HEAD:refs/heads/gamma")
        self.say.truncate(0), self.say.seek(0)
        rc, wt = self.merge("a")
        self.assertEqual(rc, 0, self.out())
        tip = self.rel()["tip"]
        self.assertEqual(tip, self.rel()["base"])
        self.assertIn(f"ship.py gamma --redeploy {tip[:7]}", self.out())
        self.assertIn(f"ship.py prod --confirm-prod {tip[:7]}", self.out())

    def test_a_group_goes_in_whole_or_not_at_all(self):
        self.branch("a", {"a.txt": "a"})
        self.branch("b", {"b.txt": "b"}, frm="origin/a")
        self.ready("a")
        self.ready("b", with_=["a"])
        release.cmd_set_state(self.work, "a", "held", "maintainer", say=self.sayfn)
        with self.assertRaisesRegex(release.Refused, r"b goes in together.*not named: a \(held\)"):
            self.merge()
        self.assertIsNone(self.rel())


class Named(Env):
    def two(self):
        self.branch("a", {"a.txt": "a"})
        self.branch("b", {"b.txt": "b"})
        self.ready("a")
        self.ready("b")

    def test_no_names_is_refused_with_the_command_that_ships_them_all(self):
        self.two()
        with self.assertRaises(release.Refused) as cm:
            release.cmd_merge(self.work, self.root / "release-wt", say=self.sayfn)
        self.assertIn("python tools/release.py merge a b", str(cm.exception))
        self.assertIn("summary b", str(cm.exception))
        self.assertIsNone(self.rel())
        self.assertFalse((self.root / "release-wt").exists())

    def test_a_ready_branch_not_named_is_left_out_and_stays_ready(self):
        self.two()
        rc, wt = self.merge("a")
        self.assertEqual(rc, 0, self.out())
        self.assertEqual(set(self.rel()["members"]), {"a"})
        self.assertFalse((wt / "b.txt").exists())
        self.assertRegex(self.out(), r"Left out:\n  b \w{7}  summary b")
        self.assertEqual(self.state()["entries"]["b"]["state"], "ready")

    def test_a_name_that_is_not_queued_or_not_ready_is_refused_before_building(self):
        self.two()
        with self.assertRaisesRegex(release.Refused, "ghost is not queued"):
            self.merge("a", "ghost")
        release.cmd_set_state(self.work, "b", "held", "maintainer", say=self.sayfn)
        with self.assertRaisesRegex(release.Refused, "b is held, not ready"):
            self.merge("a", "b")
        self.assertFalse((self.root / "release-wt").exists())

    def test_an_unnamed_group_member_is_refused_by_name(self):
        self.branch("a", {"a.txt": "a"})
        self.branch("b", {"b.txt": "b"}, frm="origin/a")
        self.ready("a")
        self.ready("b", with_=["a"])
        with self.assertRaisesRegex(release.Refused, r"not named: b \(ready\)"):
            self.merge("a")

    def test_a_branch_on_gamma_only_is_a_member_and_one_on_main_is_refused(self):
        self.two()
        rc, wt = self.merge("a")
        sh(wt, "git", "push", "-q", "origin", "HEAD:refs/heads/gamma")
        rc, wt = self.merge("a", "b")
        self.assertEqual(rc, 0, self.out())
        self.assertEqual(set(self.rel()["members"]), {"a", "b"})
        sh(wt, "git", "push", "-q", "origin", "HEAD:refs/heads/main")
        with self.assertRaisesRegex(release.Refused, "a is already on origin/main"):
            self.merge("a")


class Leftovers(Env):
    def on_gamma_directly(self, name="stray.txt"):
        sh(self.work, "git", "checkout", "-q", "-B", "gamma", "origin/gamma")
        self.write(name, "s")
        sha = self.commit("pushed straight to gamma")
        sh(self.work, "git", "push", "-q", "origin", "gamma")
        return sha

    def queue_a(self):
        self.branch("a", {"a.txt": "a"})
        self.ready("a")

    def test_a_commit_nobody_named_leaves_the_release_invalid(self):
        stray = self.on_gamma_directly()
        self.queue_a()
        rc, wt = self.merge()
        c = self.rel()
        self.assertEqual((rc, c["state"]), (1, "invalid"))
        for word in (stray[:7], "pushed straight to gamma", "--also", "release.py undo", "release.py merge"):
            self.assertIn(word, c["invalid_reason"])
        self.assertFalse(release.check_ship(self.work, "gamma", c["tip"])[0])

    def test_an_earlier_unshipped_branch_is_a_leftover_until_it_is_named(self):
        self.queue_a()
        rc, wt = self.merge()
        sh(wt, "git", "push", "-q", "origin", "HEAD:refs/heads/gamma")
        self.branch("b", {"b.txt": "b"})
        self.ready("b")
        self.assertEqual(self.merge("b")[0], 1)
        self.assertIn("a: a.txt", self.rel()["invalid_reason"])
        self.assertEqual(self.merge("a", "b")[0], 0, self.out())

    def test_a_hand_edited_merge_is_a_leftover_and_a_clean_one_is_not(self):
        self.branch("x", {"x.txt": "x"})
        sh(self.work, "git", "checkout", "-q", "-B", "gamma", "origin/gamma")
        sh(self.work, "git", "merge", "-q", "--no-ff", "--no-commit", "origin/x")
        self.write("slipped.txt", "in the merge only")
        hand = self.commit("Merge x with an extra edit")
        main = sh(self.work, "git", "rev-parse", "origin/main")
        x = sh(self.work, "git", "rev-parse", "origin/x")
        self.assertEqual(release.leftovers(self.work, hand, main, [x], []),
                         [(hand[:7], "Merge x with an extra edit")])
        sh(self.work, "git", "reset", "-q", "--hard", "origin/main")
        sh(self.work, "git", "merge", "-q", "--no-ff", "-m", "clean", x)
        self.assertEqual(release.leftovers(self.work, "HEAD", main, [x], []), [])

    def test_also_accepts_a_real_leftover_only(self):
        stray = self.on_gamma_directly()
        self.queue_a()
        with self.assertRaisesRegex(release.Refused, "not a leftover"):
            self.merge(also=[sh(self.work, "git", "rev-parse", "origin/a")])
        self.assertIsNone(self.rel())
        rc, wt = self.merge(also=[stray[:7]])
        self.assertEqual(rc, 0, self.out())
        self.assertEqual(self.rel()["also"], {stray: "pushed straight to gamma"})
        self.assertIn(f"named with --also): {stray[:7]}", self.out())
        self.assertTrue(release.check_ship(self.work, "gamma", self.rel()["tip"])[0])

    def test_check_ship_refuses_a_leftover_for_both_stages(self):
        stray = self.on_gamma_directly()
        self.queue_a()
        rc, wt = self.merge(also=[stray])
        tip = self.rel()["tip"]
        with release.queue(self.work) as data:
            data["release"]["also"] = {}   # as a release built without the check would be
        ok, why = release.check_ship(self.work, "gamma", tip)
        self.assertFalse(ok)
        self.assertIn(stray[:7], why)
        sh(wt, "git", "push", "-q", "origin", "HEAD:refs/heads/gamma")
        ok, why = release.check_ship(self.work, "prod", tip, tip[:7])
        self.assertFalse(ok)
        self.assertIn(stray[:7], why)
        self.assertIsNone(self.rel()["approved"])

    def test_a_git_failure_inside_the_check_is_a_refusal(self):
        self.queue_a()
        self.merge()
        with mock.patch.object(release, "_unnamed", side_effect=release.Refused("git log failed: boom")):
            ok, why = release.check_ship(self.work, "gamma", self.rel()["tip"])
        self.assertEqual((ok, why), (False, "git log failed: boom"))
        with self.assertRaises(release.Refused):
            release.leftovers(self.work, "0" * 40, "origin/main", [], [])

    def test_the_mod_has_no_leftover_check(self):
        self.on_gamma_directly()
        self.queue_a()
        with mock.patch.object(release, "settings", return_value=release.MOD), \
                mock.patch.object(release, "entry_check", return_value=(True, "")):
            self.assertEqual(self.merge()[0], 0, self.out())
            self.assertTrue(release.check_ship(self.work, "gamma", self.rel()["tip"])[0])


class UndoBase(Env):
    def released(self, *names, prod=False, **files):
        """Queue and merge the named branches and put the release on gamma (and, with prod, on main)."""
        for n in names:
            if n not in self.state()["entries"]:
                self.branch(n, files.get(n) or {f"{n}.txt": n})
                self.ready(n)
        rc, wt = self.merge(*names)
        self.assertEqual(rc, 0, self.out())
        self.deploy(wt, prod)
        return wt

    def deploy(self, wt, prod=False):
        sh(wt, "git", "push", "-q", "origin", "HEAD:refs/heads/gamma")
        release.mark_shipped(self.work, "gamma", self.rel()["tip"], say=self.sayfn)
        if prod:
            release.mark_shipped(self.work, "prod", self.rel()["tip"], say=self.sayfn)
            sh(wt, "git", "push", "-q", "origin", "HEAD:refs/heads/main")

    def undo(self, *names, **kw):
        wt = self.root / "release-wt"
        return release.cmd_undo(self.work, names, worktree=wt, say=self.sayfn, **kw), wt

    def gamma_commit(self, name, text):
        sh(self.work, "git", "fetch", "-q", "origin")
        sh(self.work, "git", "checkout", "-q", "-B", "gamma", "origin/gamma")
        self.write(name, text)
        sha = self.commit("straight to gamma: " + name)
        sh(self.work, "git", "push", "-q", "origin", "gamma")
        return sha


class Undo(UndoBase):
    def test_undo_of_a_change_on_prod_goes_gamma_then_prod(self):
        self.released("a", prod=True)
        rc, wt = self.undo("a")
        self.assertEqual(rc, 0, self.out())
        c = self.rel()
        [u] = c["undoes"]["a"]
        self.assertEqual((c["kind"], c["state"], c["members"]), ("undo", "active", {}))
        self.assertEqual(sh(wt, "git", "log", "-1", "--format=%H %s"), f"{u['revert']} Undo a ({u['sha'][:7]})")
        self.assertFalse((wt / "a.txt").exists())
        self.assertIn(f"git revert {u['revert']}", self.out())
        self.assertIn("switch -c a-again origin/main", self.out())
        self.assertTrue(release.check_ship(self.work, "gamma", c["tip"])[0])
        self.deploy(wt)
        self.assertTrue(release.check_ship(self.work, "prod", c["tip"], c["tip"][:7])[0])
        self.assertEqual(release.mark_shipped(self.work, "prod", c["tip"], say=self.sayfn), 0)
        with mock.patch.dict(sys.modules, {"whats_at": mock.Mock(read_stamp=lambda s: {"commit": c["tip"]})}):
            release.cmd_status(self.work, say=self.sayfn)
        self.assertIn("undoes a", self.out())
        self.assertIn("live: yes", self.out())

    def test_undo_of_a_change_only_on_gamma_is_net_zero_and_happens_once(self):
        self.released("a")
        rc, wt = self.undo("a")
        self.assertEqual(rc, 0, self.out())
        self.assertEqual(self.state()["entries"]["a"]["state"], "ready")   # the revert is not on gamma yet
        self.deploy(wt)
        self.assertEqual(self.state()["entries"]["a"]["state"], "undone")
        with self.assertRaisesRegex(release.Refused, "a is undone, not ready|which was undone"):
            self.merge("a")
        with self.assertRaisesRegex(release.Refused, "undone by release .* has not changed"):
            self.ready("a")
        with self.assertRaisesRegex(release.Refused, "already undone"):
            self.undo("a")
        self.released("b", prod=True)   # a and its revert reach prod unnamed: together they change nothing
        self.assertFalse((wt / "a.txt").exists())

    def test_an_unshipped_undo_of_a_prod_change_has_to_be_named_or_run_again(self):
        self.released("a", prod=True)
        rc, wt = self.undo("a")
        revert = self.rel()["undoes"]["a"][0]["revert"]
        self.deploy(wt)
        self.branch("b", {"b.txt": "b"})
        self.ready("b")
        self.assertEqual(self.merge("b")[0], 1)
        self.assertIn(revert[:7], self.rel()["invalid_reason"])
        rc, wt = self.undo("a", keep=[])
        self.assertEqual(rc, 0, self.out())
        self.assertEqual(self.rel()["undoes"]["a"][0]["revert"], revert)   # no second revert
        self.assertEqual(self.rel()["tip"], self.rel()["base"])
        self.assertEqual(self.merge("b", also=[revert])[0], 0, self.out())

    def test_branches_readied_with_each_other_are_undone_together(self):
        self.branch("a", {"a.txt": "a"})
        self.branch("b", {"b.txt": "b"}, frm="origin/a")
        self.ready("a")
        self.ready("b", with_=["a"])
        self.released("a", "b", prod=True)
        rc, wt = self.undo("a")
        self.assertEqual(rc, 0, self.out())
        self.assertIn("a, b were readied together", self.out())
        self.assertEqual(set(self.rel()["undoes"]), {"a", "b"})
        self.assertFalse((wt / "a.txt").exists() or (wt / "b.txt").exists())

    def test_a_member_that_went_in_inside_its_partners_merge_is_covered_by_it(self):
        self.branch("a", {"a.txt": "a"})
        self.branch("b", {"b.txt": "b"}, frm="origin/a")
        self.ready("b", with_=["a"])   # readied first, so its merge brings a in
        self.ready("a", with_=["b"])
        self.released("a", "b")
        rc, wt = self.undo("a")
        self.assertEqual(rc, 0, self.out())
        u = self.rel()["undoes"]
        self.assertEqual(u["a"][0]["merge"], u["b"][0]["merge"])
        self.assertFalse((wt / "a.txt").exists() or (wt / "b.txt").exists())

    def test_nothing_to_undo_is_refused(self):
        self.branch("a", {"a.txt": "a"})
        self.ready("a")
        with self.assertRaisesRegex(release.Refused, "not a member of any recorded release"):
            self.undo("a")
        self.merge("a")   # built, never put on gamma
        with self.assertRaisesRegex(release.Refused, "no first-parent merge on origin/gamma"):
            self.undo("a")

    def test_a_conflict_refuses_and_leaves_worktree_and_queue_as_they_were(self):
        self.released("a", a={"shared.txt": "line1\nA\nline3\n"})
        later = self.gamma_commit("shared.txt", "line1\nlater\nline3\n")
        before = (release.common_dir(self.work) / release.QUEUE_FILE).read_bytes()
        with self.assertRaisesRegex(release.Refused, "shared.txt: a later change builds on this one"):
            self.undo("a")
        wt = self.root / "release-wt"
        self.assertEqual(sh(wt, "git", "status", "--porcelain"), "")
        self.assertEqual(sh(wt, "git", "rev-parse", "HEAD"), later)
        self.assertEqual((release.common_dir(self.work) / release.QUEUE_FILE).read_bytes(), before)

    def test_another_unshipped_change_needs_keep(self):
        self.released("a")
        self.released("a", "b")
        with self.assertRaisesRegex(release.Refused, r"(?s)b: b.txt.*--keep"):
            self.undo("a")
        self.assertEqual(self.state()["entries"]["a"]["state"], "ready")
        self.assertEqual(sh(self.root / "release-wt", "git", "rev-parse", "HEAD"),
                         sh(self.work, "git", "rev-parse", "origin/gamma"))
        rc, wt = self.undo("a", keep=["b"])
        self.assertEqual(rc, 0, self.out())
        c = self.rel()
        self.assertEqual(list(c["members"]), ["b"])
        self.assertTrue((wt / "b.txt").exists())
        self.deploy(wt)
        self.assertTrue(release.check_ship(self.work, "prod", c["tip"], c["tip"][:7])[0])
        release.mark_shipped(self.work, "prod", c["tip"], say=self.sayfn)
        self.assertNotIn("b", self.state()["entries"])

    def test_keep_refuses_a_held_change(self):
        self.released("a")
        self.released("a", "b")
        release.cmd_set_state(self.work, "b", "held", "maintainer", say=self.sayfn)
        with self.assertRaisesRegex(release.Refused, "--keep b: it is held"):
            self.undo("a", keep=["b"])

    def test_stored_data_needs_a_reason(self):
        no_intent = mock.patch.object(release, "intent_ready", return_value=None)   # these paths count as UI changes
        no_intent.start()
        self.addCleanup(no_intent.stop)
        for path in ("run.py", "infra/lambda/ingest/x.py", "tools/rebuild_scope.py"):
            with self.subTest(path):
                name = path.split("/")[-1][:-3]
                self.released(name, prod=True, **{name: {path: "x = 1\n"}})
                with self.assertRaisesRegex(release.Refused, "does not restore stored player data"):
                    self.undo(name)
                self.assertEqual(self.undo(name, data_ok="nothing was written")[0], 0, self.out())
                self.assertEqual(self.rel()["data_ok"], "nothing was written")

    def test_a_failure_before_the_release_is_written_leaves_the_queue_untouched(self):
        self.released("a")
        before = (release.common_dir(self.work) / release.QUEUE_FILE).read_bytes()
        with mock.patch.object(release, "take_also", side_effect=RuntimeError("boom")):
            with self.assertRaisesRegex(RuntimeError, "boom"):
                self.undo("a")
        self.assertEqual((release.common_dir(self.work) / release.QUEUE_FILE).read_bytes(), before)
        wt = self.root / "release-wt"
        self.assertEqual(sh(wt, "git", "rev-parse", "HEAD"), sh(self.work, "git", "rev-parse", "origin/gamma"))

    def test_a_merge_over_an_undo_that_never_reached_gamma_says_so(self):
        self.released("a", prod=True)
        self.undo("a")
        self.branch("b", {"b.txt": "b"})
        self.ready("b")
        self.merge("b")
        self.assertIn("never reached gamma", self.out())

    def test_the_mod_has_no_undo(self):
        with mock.patch.object(release, "settings", return_value=release.MOD):
            with self.assertRaisesRegex(release.Refused, "site repo"):
                self.undo("a")


class BringBack(UndoBase):
    def setUp(self):
        super().setUp()
        self.released("a", prod=True)
        self.old = sh(self.work, "git", "rev-parse", "origin/a")
        self.branch("between", {"between.txt": "b"})   # cut from main while a was live
        rc, self.wt = self.undo("a")
        self.assertEqual(rc, 0, self.out())
        self.revert = self.rel()["undoes"]["a"][0]["revert"]
        self.deploy(self.wt)

    def test_the_old_branch_and_anything_holding_its_commits_are_refused(self):
        with self.assertRaisesRegex(release.Refused, f"git revert {self.revert}"):
            self.ready("a")
        self.branch("a", {"a.txt": "a", "more.txt": "m"}, frm=self.old)   # same name, new commits
        with self.assertRaisesRegex(release.Refused, "would silently not ship"):
            self.ready("a")

    def test_an_unrelated_branch_cut_while_the_change_was_live_is_accepted(self):
        self.ready("between")
        self.assertEqual(self.merge("between")[0], 1)   # the undo is not on prod yet: it has to be named
        self.assertEqual(self.merge("between", also=[self.revert])[0], 0, self.out())

    def test_a_re_landed_branch_passes_and_restores_the_file(self):
        sh(self.wt, "git", "push", "-q", "origin", "HEAD:refs/heads/main")
        sh(self.work, "git", "fetch", "-q", "origin")
        sh(self.work, "git", "switch", "-q", "-c", "a-again", "origin/main")
        sh(self.work, "git", "revert", "--no-edit", self.revert)
        self.ready("a-again")
        rc, wt = self.merge("a-again")
        self.assertEqual(rc, 0, self.out())
        self.assertEqual((wt / "a.txt").read_text(), "a")
        self.assertTrue(release.check_ship(self.work, "gamma", self.rel()["tip"])[0])


class BringBackNames(UndoBase):
    def test_a_rework_under_a_new_name_is_refused_and_a_reused_name_from_main_is_not(self):
        self.released("a", prod=True)
        old = sh(self.work, "git", "rev-parse", "origin/a")
        rc, wt = self.undo("a")
        self.deploy(wt, prod=True)
        sh(self.work, "git", "fetch", "-q", "origin")
        self.branch("A-fixed", {"fix.txt": "f"}, frm=old)
        with self.assertRaisesRegex(release.Refused, "A-fixed carries a, which was undone"):
            self.ready("A-fixed")
        self.branch("a", {"new.txt": "n"})   # unrelated work under the old name
        self.assertEqual(self.ready("a"), 0)


class UndoStacked(UndoBase):
    def test_a_branch_stacked_on_an_undone_change_is_refused(self):
        self.released("a")
        self.branch("stacked", {"s.txt": "s"}, frm="origin/a")
        rc, wt = self.undo("a")
        self.deploy(wt)
        with self.assertRaisesRegex(release.Refused, "stacked carries a, which was undone"):
            self.ready("stacked")

    def test_a_re_landed_change_only_on_gamma_is_net_zero(self):
        self.released("a")
        rc, wt = self.undo("a")
        revert = self.rel()["undoes"]["a"][0]["revert"]
        self.deploy(wt)
        sh(self.work, "git", "fetch", "-q", "origin")
        sh(self.work, "git", "switch", "-q", "-c", "a-again", "origin/gamma")
        sh(self.work, "git", "revert", "--no-edit", revert)
        again = sh(self.work, "git", "rev-parse", "HEAD")
        sh(self.work, "git", "push", "-q", "origin", "HEAD:refs/heads/gamma")
        main = sh(self.work, "git", "rev-parse", "origin/main")
        left = release.release_leftovers(self.work, self.state(), {"members": {"x": again}}, again, main)
        self.assertEqual(left, [])


class UndoSeveral(UndoBase):
    """One branch name released twice."""

    def two(self, first_prod, second_prod=False):
        self.released("a", prod=first_prod)
        self.branch("a", {"a2.txt": "two"}, frm="origin/a")
        self.ready("a")
        self.released("a", prod=second_prod)

    def test_a_newer_build_that_never_reached_gamma_does_not_hide_the_live_one(self):
        self.released("a", prod=True)
        self.branch("a", {"a2.txt": "two"}, frm="origin/a")
        self.ready("a")
        self.merge("a")
        rc, wt = self.undo("a")
        self.assertEqual(rc, 0, self.out())
        self.assertFalse((wt / "a.txt").exists())

    def test_several_only_on_gamma_are_all_undone(self):
        self.two(False)
        rc, wt = self.undo("a")
        self.assertEqual(rc, 0, self.out())
        self.assertEqual(len(self.rel()["undoes"]["a"]), 2)
        self.assertFalse((wt / "a.txt").exists() or (wt / "a2.txt").exists())

    def refusal(self):
        with self.assertRaises(release.Refused) as cm:
            self.undo("a")
        text = str(cm.exception)
        return text, re.findall(r"^  ([0-9a-f]{7})  ", text, re.M)

    def test_several_with_both_on_prod_need_a_choice(self):
        self.two(True, True)
        text, (new, old) = self.refusal()
        self.assertEqual(text.count("on prod  "), 2)
        self.assertIn(f"undo a --merge {new}", text)
        self.assertIn("undo a --all", text)
        rc, wt = self.undo("a", merges=[new])
        self.assertEqual(rc, 0, self.out())
        self.assertIn(f"Stays: a merge {old}", self.out())
        self.assertTrue((wt / "a.txt").exists())
        self.assertFalse((wt / "a2.txt").exists())
        rc, wt = self.undo("a", every=True)
        self.assertEqual(rc, 0, self.out())
        self.assertFalse((wt / "a.txt").exists() or (wt / "a2.txt").exists())

    def test_one_on_prod_one_on_gamma(self):
        self.two(True)
        text, (new, old) = self.refusal()
        self.assertIn("only on gamma", text)
        with self.assertRaisesRegex(release.Refused, r"(?s)a2\.txt.*--keep"):   # the unchosen gamma one is a leftover
            self.undo("a", merges=[old])
        rc, wt = self.undo("a", merges=[old], keep=["a"])
        self.assertEqual(rc, 0, self.out())
        self.assertTrue((wt / "a2.txt").exists())
        self.assertFalse((wt / "a.txt").exists())
        rc, wt = self.undo("a", every=True)
        self.assertEqual(rc, 0, self.out())
        self.assertFalse((wt / "a.txt").exists() or (wt / "a2.txt").exists())
        with self.assertRaisesRegex(release.Refused, "not a merge of the named"):
            self.undo("a", merges=["0000000"], every=True)


    def pending_newest(self):
        """Two merges on prod, the newest undone on gamma, then that undo release superseded by another merge."""
        self.two(True, True)
        _, (new, old) = self.refusal()
        rc, wt = self.undo("a", merges=[new])
        self.assertEqual(rc, 0, self.out())
        revert = self.rel()["undoes"]["a"][0]["revert"]
        self.deploy(wt)
        self.branch("b", {"b.txt": "b"})
        self.ready("b")
        self.assertEqual(self.merge("b")[0], 1)
        self.say.truncate(0), self.say.seek(0)
        return wt, new, old, revert

    def test_rerun_with_merge_picks_the_pending_one_again(self):
        wt, new, old, revert = self.pending_newest()
        rc, wt = self.undo("a", merges=[new])
        self.assertEqual(rc, 0, self.out())
        self.assertEqual([u["revert"] for u in self.rel()["undoes"]["a"]], [revert])
        self.assertIn(f"Stays: a merge {old}", self.out())
        self.assertTrue((wt / "a.txt").exists())

    def test_rerun_without_flags_ships_only_the_pending_one(self):
        wt, new, old, revert = self.pending_newest()
        rc, wt = self.undo("a")
        self.assertEqual(rc, 0, self.out())
        self.assertEqual([u["revert"] for u in self.rel()["undoes"]["a"]], [revert])
        self.assertIn(f"Stays: a merge {old}", self.out())
        self.assertTrue((wt / "a.txt").exists())

    def test_rerun_with_all_takes_pending_and_live(self):
        wt, new, old, revert = self.pending_newest()
        rc, wt = self.undo("a", every=True)
        self.assertEqual(rc, 0, self.out())
        self.assertEqual(len(self.rel()["undoes"]["a"]), 2)
        self.assertFalse((wt / "a.txt").exists() or (wt / "a2.txt").exists())

    def test_an_unpicked_pending_revert_is_a_leftover(self):
        wt, new, old, revert = self.pending_newest()
        with self.assertRaisesRegex(release.Refused, f"(?s)nobody named.*{revert[:7]}"):
            self.undo("a", merges=[old])
        self.assertEqual(self.undo("a", merges=[old], also=[revert])[0], 0, self.out())
        self.assertEqual(len(self.rel()["undoes"]["a"]), 1)


class UndoKeepGroup(UndoBase):
    def test_keep_takes_the_whole_with_group_unless_it_is_on_main(self):
        self.released("a")
        self.branch("b", {"b.txt": "b"})
        self.branch("c", {"c.txt": "c"})
        self.ready("b")
        self.ready("c", with_=["b"])
        self.released("a", "b", "c")
        with self.assertRaisesRegex(release.Refused, r"readied together with c \(--with\)"):
            self.undo("a", keep=["b"])
        rc, wt = self.undo("a", keep=["b", "c"])
        self.assertEqual(rc, 0, self.out())


class UndoQueue(UndoBase):
    def test_an_abandoned_undo_leaves_the_branch_usable(self):
        self.released("a")
        self.assertEqual(self.undo("a")[0], 0, self.out())
        self.assertEqual(self.state()["entries"]["a"]["state"], "ready")
        self.assertEqual(self.ready("a"), 0)
        self.assertEqual(self.merge("a")[0], 0, self.out())

    def test_a_skipped_mark_shipped_is_still_refused_by_ancestry(self):
        self.released("a")
        rc, wt = self.undo("a")
        sh(wt, "git", "push", "-q", "origin", "HEAD:refs/heads/gamma")
        self.assertEqual(self.state()["entries"]["a"]["state"], "ready")
        for again in (lambda: self.ready("a"), lambda: self.merge("a")):
            with self.assertRaisesRegex(release.Refused, "which was undone"):
                again()

    def test_a_newer_queued_sha_is_not_marked_undone(self):
        self.released("a")
        rc, wt = self.undo("a")
        with release.queue(self.work) as data:
            data["entries"]["a"]["sha"] = "f" * 40
        self.deploy(wt)
        self.assertEqual(self.state()["entries"]["a"]["state"], "ready")

    def test_nothing_to_push_prints_commands_for_prod(self):
        self.released("a", prod=True)
        rc, wt = self.undo("a")
        self.deploy(wt)
        self.say.truncate(0), self.say.seek(0)
        rc, wt = self.undo("a")
        tip = self.rel()["tip"]
        self.assertIn(f"ship.py gamma --redeploy {tip[:7]}", self.out())
        self.assertIn("release.py intent run gamma", self.out())
        self.assertIn(f"ship.py prod --confirm-prod {tip[:7]}", self.out())
        self.assertTrue(release.check_ship(self.work, "prod", tip, tip[:7])[0])
        (release.common_dir(self.work) / release.GAMMA_OK_FILE).write_text(tip)
        self.say.truncate(0), self.say.seek(0)
        self.undo("a")
        self.assertNotIn("--redeploy", self.out())

    def test_a_bad_also_leaves_worktree_and_release_as_they_were(self):
        wt = self.released("a")
        self.gamma_commit("x.txt", "x")
        before = (release.common_dir(self.work) / release.QUEUE_FILE).read_bytes()
        head = sh(wt, "git", "rev-parse", "HEAD")
        with self.assertRaisesRegex(release.Refused, "not a leftover"):
            self.undo("a", also=["origin/main"])
        self.assertEqual(sh(wt, "git", "rev-parse", "HEAD"), head)
        self.assertEqual((release.common_dir(self.work) / release.QUEUE_FILE).read_bytes(), before)

    def test_net_zero_skips_reverts_already_on_main(self):
        self.released("a", prod=True)
        rc, wt = self.undo("a")
        self.deploy(wt, prod=True)
        main = sh(self.work, "git", "rev-parse", "HEAD")
        sh(self.work, "git", "fetch", "-q", "origin")
        main = sh(self.work, "git", "rev-parse", "origin/main")
        with mock.patch.object(release, "contained", side_effect=AssertionError("per-record call")):
            self.assertEqual(release.net_zero(self.work, self.state(), main, main), set())


class WaitQuiet(Env):
    def setUp(self):
        super().setUp()
        self.branch("a", {"a.txt": "a"})
        self.branch("b", {"b.txt": "b"})
        self.ready("a")
        self.t = release._epoch(release.now())
        self.slept = []

    def clock(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s
        if self.on_sleep:
            self.on_sleep(len(self.slept))

    on_sleep = None

    def run_merge(self, quiet, wait_max=20.0, names=("a",)):
        return release.cmd_merge(self.work, self.root / "release-wt", say=self.sayfn, quiet=quiet,
                                 wait_max=wait_max, sleep=self.sleep, clock=self.clock, branches=list(names))

    def test_already_quiet_merges_immediately(self):
        self.t += 600
        self.assertEqual(self.run_merge(5), 0, self.out())
        self.assertEqual(self.slept, [])
        self.assertEqual(set(self.rel()["members"]), {"a"})

    def test_new_ready_mid_wait_extends_the_wait(self):
        def arrive(n):
            if n == 4:   # one minute in: b is queued, restarting the quiet window
                self.ready("b")
                e = self.state()
                e["entries"]["b"]["ready_at"] = datetime.datetime.fromtimestamp(
                    self.t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                (release.common_dir(self.work) / release.QUEUE_FILE).write_text(json.dumps(e))
        self.on_sleep = arrive
        self.assertEqual(self.run_merge(2, names=("a", "b")), 0, self.out())
        self.assertGreaterEqual(sum(self.slept), 180)   # a alone was quiet at 120 s; b restarted the window
        self.assertEqual(set(self.rel()["members"]), {"a", "b"})
        self.assertIn("waiting: last ready", self.out())

    def test_cap_reached_merges_anyway_and_says_so(self):
        def keep_busy(n):
            e = self.state()
            e["entries"]["a"]["ready_at"] = datetime.datetime.fromtimestamp(
                self.t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            (release.common_dir(self.work) / release.QUEUE_FILE).write_text(json.dumps(e))
        self.on_sleep = keep_busy
        self.assertEqual(self.run_merge(5, wait_max=1), 0, self.out())
        self.assertIn("cap of 1m reached", self.out())
        self.assertLessEqual(sum(self.slept), 75)
        self.assertEqual(set(self.rel()["members"]), {"a"})

    def test_no_flag_does_not_wait(self):
        self.assertEqual(self.run_merge(None), 0, self.out())
        self.assertEqual(self.slept, [])
        self.assertNotIn("waiting", self.out())


class MidMerge(Env):
    """A ready/drop/hold that lands while the merge is building (ENTRY_CHECK can take minutes) is neither
    blocked nor lost: the release it touches is written invalid, with that reason."""

    def merge_with(self, during):
        real = release.entry_check

        def check(*a, **k):
            if not getattr(check, "done", False):
                check.done = True
                during()          # runs with the shipper lock held and the queue lock free
            return real(*a, **k)
        with mock.patch.object(release, "entry_check", check):
            return release.cmd_merge(self.work, worktree=str(self.root / "release-wt"), say=self.sayfn, branches=["a", "b"])

    def setUp(self):
        super().setUp()
        self.branch("a", {"a.txt": "a"})
        self.branch("b", {"b.txt": "b"})
        self.ready("a")
        self.ready("b")

    def rel(self):
        return self.state()["release"]

    def state(self):
        return release.read_state(self.work)

    def test_a_drop_mid_merge_makes_the_release_invalid(self):
        rc = self.merge_with(lambda: release.cmd_set_state(self.work, "b", "dropped", "dropped", say=self.sayfn))
        c = self.rel()
        self.assertEqual(rc, 1, self.out())
        self.assertEqual(c["state"], "invalid")
        self.assertIn("b was dropped", c["invalid_reason"])
        self.assertEqual(self.state()["entries"]["b"]["state"], "dropped")   # the drop was not lost

    def test_a_hold_mid_merge_makes_the_release_invalid(self):
        self.merge_with(lambda: release.cmd_set_state(self.work, "a", "held", "maintainer", say=self.sayfn))
        c = self.rel()
        self.assertEqual(c["state"], "invalid")
        self.assertIn("a was held", c["invalid_reason"])
        self.assertEqual(self.state()["entries"]["a"]["state"], "held")

    def test_a_new_sha_mid_merge_makes_the_release_invalid(self):
        def move():
            self.branch("a", {"a.txt": "a", "more.txt": "m"})
            self.ready("a")
        self.merge_with(move)
        c = self.rel()
        self.assertEqual(c["state"], "invalid")
        self.assertIn("a moved to", c["invalid_reason"])
        self.assertEqual(self.state()["entries"]["a"]["state"], "ready")

    def test_a_new_entry_mid_merge_is_kept_and_does_not_invalidate(self):
        def add():
            self.branch("c", {"c.txt": "c"})
            self.ready("c")
        rc = self.merge_with(add)
        self.assertEqual(rc, 0, self.out())
        self.assertEqual(self.rel()["state"], "active")
        self.assertEqual(set(self.rel()["members"]), {"a", "b"})
        self.assertEqual(self.state()["entries"]["c"]["state"], "ready")

    def test_a_changed_with_set_mid_merge_makes_the_release_invalid(self):
        self.merge_with(lambda: self.ready("a", with_=["b"]))
        c = self.rel()
        self.assertEqual(c["state"], "invalid")
        self.assertIn("--with set changed", c["invalid_reason"])

    def test_an_unchanged_merge_stays_active(self):
        self.assertEqual(self.merge_with(lambda: None), 0, self.out())
        self.assertEqual(self.rel()["state"], "active")


class Settings(Env):
    def test_a_repo_without_ship_py_gets_the_mod_settings(self):
        (self.work / "tools" / "ship.py").unlink()
        cfg = release.settings(self.work)
        self.assertEqual(cfg["INFRA_PATHS"], [])
        self.assertEqual(cfg["ENTRY_CHECK"][:2], ["dotnet", "build"])
        self.assertIn("install_local", cfg["NEXT"])
        self.assertEqual(release.settings(self.work.parent), release.MOD)


class Ship(Env):
    def built(self):
        self.branch("a", {"a.txt": "a"})
        self.ready("a")
        rc, wt = self.merge()
        self.assertEqual(rc, 0, self.out())
        return wt, self.rel()

    def test_gamma_ok_only_for_the_active_tip(self):
        wt, c = self.built()
        self.assertTrue(release.check_ship(self.work, "gamma", c["tip"])[0])
        ok, why = release.check_ship(self.work, "gamma", sh(self.work, "git", "rev-parse", "origin/main"))
        self.assertFalse(ok)
        self.assertIn("release.py", why)
        self.assertFalse(release.check_ship(self.work, "gamma", "0" * 40)[0])

    def test_gamma_refuses_with_no_release(self):
        ok, why = release.check_ship(self.work, "gamma", "a" * 40)
        self.assertFalse(ok)
        self.assertIn("release.py ready", why)

    def on_gamma(self, wt):
        sh(wt, "git", "push", "-q", "-f", "origin", "HEAD:refs/heads/gamma")

    def test_prod_needs_the_matching_confirm_and_records_approval(self):
        wt, c = self.built()
        self.on_gamma(wt)
        tip = c["tip"]
        self.assertFalse(release.check_ship(self.work, "prod", tip)[0])
        ok, why = release.check_ship(self.work, "prod", tip, "deadbee")
        self.assertFalse(ok)
        self.assertIn("deadbee", why)
        self.assertIsNone(self.rel()["approved"])
        self.assertTrue(release.check_ship(self.work, "prod", tip, tip[:7])[0])
        self.assertEqual(self.rel()["approved"], tip)

    def test_prod_refuses_an_invalidated_release(self):
        wt, c = self.built()
        self.on_gamma(wt)
        release.cmd_set_state(self.work, "a", "held", "maintainer", say=self.sayfn)
        ok, why = release.check_ship(self.work, "prod", c["tip"], c["tip"][:7])
        self.assertFalse(ok)
        self.assertIn("invalid", why)

    def test_prod_ignores_main_moving(self):
        """Prod fast-forwards main to gamma; ship.py's own plan refuses a main that gamma lacks, not this gate."""
        wt, c = self.built()
        self.on_gamma(wt)
        sh(self.work, "git", "checkout", "-q", "main")
        self.write("moved.txt", "m")
        self.commit("main moves")
        sh(self.work, "git", "push", "-q", "origin", "main")
        ok, why = release.check_ship(self.work, "prod", c["tip"], c["tip"][:7])
        self.assertTrue(ok, why)

    def test_gamma_refuses_when_gamma_moved_since_the_merge(self):
        wt, c = self.built()
        self.write("g.txt", "g")
        sh(self.work, "git", "checkout", "-q", "gamma")
        self.write("g.txt", "g")
        self.commit("someone else lands on gamma")
        sh(self.work, "git", "push", "-q", "origin", "gamma")
        ok, why = release.check_ship(self.work, "gamma", c["tip"])
        self.assertFalse(ok)
        self.assertIn("gamma moved since the release was merged", why)
        self.assertIn("release.py merge", why)
        self.assertNotIn("train", why)

    def test_mark_shipped_prod_clears_the_members(self):
        wt, c = self.built()
        self.branch("keep", {"keep.txt": "k"})
        self.ready("keep")
        self.assertEqual(release.mark_shipped(self.work, "gamma", c["tip"], say=self.sayfn), 0)
        self.assertIn("gamma_deployed_at", self.rel())
        self.assertEqual(release.mark_shipped(self.work, "prod", c["tip"], say=self.sayfn), 0)
        s = self.state()
        self.assertEqual(s["release"]["state"], "deployed")
        self.assertNotIn("a", s["entries"])
        self.assertIn("keep", s["entries"])
        self.assertFalse(release.check_ship(self.work, "gamma", c["tip"])[0])

    def test_prod_refuses_when_gamma_moved_off_the_release(self):
        wt, c = self.built()
        sh(self.work, "git", "push", "-q", "-f", "origin", "origin/main:refs/heads/gamma")   # gamma is not at the tip
        ok, why = release.check_ship(self.work, "prod", c["tip"], c["tip"][:7])
        self.assertFalse(ok)
        self.assertIn("gamma moved", why)
        self.assertIsNone(self.rel()["approved"])

    def test_a_read_only_check_never_records_the_approval(self):
        wt, c = self.built()
        self.on_gamma(wt)
        ok, why = release.check_ship(self.work, "prod", c["tip"], c["tip"][:7], record=False)
        self.assertTrue(ok, why)
        self.assertIsNone(self.rel()["approved"])

    def test_mark_shipped_of_an_invalidated_release_records_nothing_and_says_so(self):
        wt, c = self.built()
        release.cmd_set_state(self.work, "a", "held", "maintainer", say=self.sayfn)
        for stage in ("gamma", "prod"):
            self.say.truncate(0), self.say.seek(0)
            self.assertEqual(release.mark_shipped(self.work, stage, c["tip"], say=self.sayfn), 1)
            self.assertIn(f"{c['tip'][:7]} was deployed to {stage} but the release was invalidated", self.out())
            self.assertIn("tell the maintainer", self.out())
        s = self.state()
        self.assertEqual(s["release"]["state"], "invalid")
        self.assertNotIn("gamma_deployed_at", s["release"])
        self.assertIn("a", s["entries"])

    def test_status_says_deployed_is_not_proof_it_is_live(self):
        self.built()
        release.cmd_status(self.work, say=self.sayfn)
        self.assertIn("whats_at.py", self.out())

    def status_live(self, stage, served=None, exc=None, mod=False):
        wt, c = self.built()
        if stage == "gamma":
            release.mark_shipped(self.work, "gamma", c["tip"], say=self.sayfn)
        elif stage == "prod":
            release.mark_shipped(self.work, "prod", c["tip"], say=self.sayfn)
        stamp = mock.Mock(side_effect=exc) if exc else mock.Mock(return_value={"commit": served or c["tip"]})
        fake = mock.Mock(read_stamp=stamp)
        extra = [mock.patch.object(release, "settings", return_value=release.MOD)] if mod else []
        with mock.patch.dict(sys.modules, {"whats_at": fake}):
            for m in extra:
                m.start()
            try:
                release.cmd_status(self.work, say=self.sayfn)
            finally:
                for m in extra:
                    m.stop()
        return c, stamp

    def test_status_live_yes_for_a_deployed_release(self):
        c, stamp = self.status_live("prod")
        self.assertIn(f"live: yes (serves {c['tip'][:7]})", self.out())
        stamp.assert_called_once_with("prod")

    def test_status_live_checks_gamma_after_a_gamma_deploy(self):
        c, stamp = self.status_live("gamma")
        self.assertIn(f"live: yes (serves {c['tip'][:7]})", self.out())
        stamp.assert_called_once_with("gamma")

    def test_status_live_no_when_another_sha_is_served(self):
        self.status_live("prod", served="e" * 40)
        self.assertIn("live: NO, serves eeeeeee", self.out())

    def test_status_live_unknown_on_a_network_error_and_never_fails(self):
        wt, c = self.built()
        release.mark_shipped(self.work, "prod", c["tip"], say=self.sayfn)
        with mock.patch.dict(sys.modules, {"whats_at": mock.Mock(read_stamp=mock.Mock(side_effect=OSError("boom")))}):
            self.assertEqual(release.cmd_status(self.work, say=self.sayfn), 0)
        self.assertIn("live: unknown (boom)", self.out())

    def test_status_live_skipped_before_any_deploy(self):
        c, stamp = self.status_live(None)
        stamp.assert_not_called()
        self.assertNotIn("live:", self.out())

    def test_status_live_for_the_mod_is_not_available(self):
        c, stamp = self.status_live("prod", mod=True)
        self.assertIn("live check: not available for mod test builds (use install_local --verify-loaded)", self.out())
        stamp.assert_not_called()

    def test_mark_shipped_ignores_a_non_release_sha(self):
        wt, c = self.built()
        self.assertEqual(release.mark_shipped(self.work, "prod", "f" * 40, say=self.sayfn), 1)
        self.assertEqual(self.rel()["state"], "active")
        self.assertIn("a", self.state()["entries"])


class Concurrency(Env):
    def test_concurrent_ready_writes_keep_every_entry(self):
        names = [f"p{i}" for i in range(6)]
        for n in names:
            self.branch(n, {f"{n}.txt": n})
        procs = [subprocess.Popen([sys.executable, str(TOOLS / "release.py"), "ready", n, "--summary", n],
                                  cwd=self.work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                  env={**os.environ, **GIT_ENV}) for n in names]
        outs = [p.communicate()[0] for p in procs]
        self.assertEqual([p.returncode for p in procs], [0] * 6, outs)
        self.assertEqual(sorted(self.state()["entries"]), names)
        self.assertEqual(json.loads((release.common_dir(self.work) / release.QUEUE_FILE).read_text())["version"], 1)


RACER = """
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import release
lock, counter, start = Path(sys.argv[2]), Path(sys.argv[3]), float(sys.argv[4])
while time.time() < start:
    pass
for _ in range(5):
    with release.FileLock(lock):
        n = int(counter.read_text() or 0)
        time.sleep(0.01)
        counter.write_text(str(n + 1))
"""


class LockRace(unittest.TestCase):
    def test_processes_racing_on_a_fresh_lock_path_all_get_in_turn(self):
        with tempfile.TemporaryDirectory() as t:
            counter = Path(t) / "counter"
            counter.write_text("0")
            start = time.time() + 1.5
            procs = [subprocess.Popen([sys.executable, "-c", RACER, str(TOOLS), str(Path(t) / "fresh" / "q.lock"),
                                       str(counter), str(start)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                     for _ in range(3)]
            outs = [p.communicate(timeout=120)[0] for p in procs]
            self.assertEqual([p.returncode for p in procs], [0, 0, 0], outs)
            self.assertEqual(counter.read_text(), "15")
            self.assertEqual((Path(t) / "fresh" / "q.lock").stat().st_size, 0)   # nothing written into the lock file



class CycleCheck(unittest.TestCase):
    WARNING = ("WARNING Resources/DataBucketE3889A50: Circular Dependencies for resource DataBucketE3889A50. "
               "Circular dependency with [DataBucketE3889A50 -> AccessLogBucketPolicyF52D2D01 -> DataBucketE3889A50] "
               "(CloudFormation Validate)")

    def test_verdict(self):
        ok, msg = release.cycle_verdict(0, "fine\n")
        self.assertTrue(ok)
        ok, msg = release.cycle_verdict(0, "x\n" + self.WARNING + "\ny")   # cdk exits 0 on the warning
        self.assertFalse(ok)
        self.assertIn("Circular Dependencies for resource DataBucketE3889A50", msg)
        ok, msg = release.cycle_verdict(1, "ValidationError: Circular dependency between resources: [A, B]")
        self.assertFalse(ok)
        ok, msg = release.cycle_verdict(1, "synth blew up")
        self.assertFalse(ok)
        self.assertIn("synth blew up", msg)

    def repo_with_infra_change(self, name="infra/slay_my_stats/stack.py"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        r = Path(tmp.name)
        with mock.patch.dict(os.environ, GIT_ENV):
            sh(r, "git", "init", "-q", "-b", "main")
            (r / "a.py").write_text("x = 1\n")
            sh(r, "git", "add", "-A")
            sh(r, "git", "commit", "-qm", "base")
            first = sh(r, "git", "rev-parse", "HEAD")
            (r / name).parent.mkdir(parents=True, exist_ok=True)
            (r / name).write_text("y = 2\n")
            sh(r, "git", "add", "-A")
            sh(r, "git", "commit", "-qm", "change")
        return r, first

    def test_only_infra_python_and_json_trigger_it(self):
        for name, expect in (("infra/slay_my_stats/stack.py", True), ("infra/cdk.json", True),
                             ("infra/tests/test_x.py", False), ("infra/notes.md", False), ("site/x.json", False)):
            r, first = self.repo_with_infra_change(name)
            with mock.patch.dict(os.environ, GIT_ENV):
                self.assertEqual(bool(release.infra_files_changed(r, first, "HEAD")), expect, name)

    def run_entry(self, name, proc=None, env=None):
        r, first = self.repo_with_infra_change(name)
        cfg = {"ENTRY_CHECK": "compile-changed-py"}
        calls = []
        real = subprocess.run

        def fake(cmd, **kw):
            if cmd[0] == "cdk":
                calls.append(cmd)
                return proc
            return real(cmd, **kw)
        with mock.patch.dict(os.environ, {**GIT_ENV, **(env or {})}), \
                mock.patch.object(release.subprocess, "run", fake), \
                mock.patch.object(release, "common_dir", return_value=r / ".git"):
            return release.entry_check(cfg, r, first), calls

    def test_entry_bounces_on_a_cycle_warning_even_with_exit_zero(self):
        proc = mock.Mock(returncode=0, stdout=self.WARNING, stderr="")
        (ok, tail), calls = self.run_entry("infra/slay_my_stats/stack.py", proc)
        self.assertFalse(ok)
        self.assertIn("DataBucketE3889A50", tail)
        self.assertTrue(any(c[:3] == ["cdk", "synth", "SlayMyStatsGammaStack"] for c in calls))

    def test_entry_passes_on_clean_synth(self):
        proc = mock.Mock(returncode=0, stdout="", stderr="")
        (ok, tail), calls = self.run_entry("infra/slay_my_stats/stack.py", proc)
        self.assertTrue(ok)

    def test_no_synth_without_infra_changes_or_when_skipped(self):
        (ok, _), calls = self.run_entry("docs/x.py", mock.Mock(returncode=1, stdout="boom", stderr=""))
        self.assertTrue(ok)
        self.assertFalse(any(c[0] == "cdk" for c in calls))
        (ok, _), calls = self.run_entry("infra/slay_my_stats/stack.py", mock.Mock(returncode=1, stdout="boom", stderr=""),
                                        env={"RELEASE_SKIP_SYNTH": "1"})
        self.assertTrue(ok)
        self.assertFalse(any(c[0] == "cdk" for c in calls))

    def test_a_synth_that_cannot_run_bounces_the_entry(self):
        r, first = self.repo_with_infra_change()
        with mock.patch.dict(os.environ, GIT_ENV), mock.patch.object(release, "common_dir", return_value=r / ".git"), \
                mock.patch.object(release.subprocess, "run", side_effect=release.subprocess.TimeoutExpired("cdk", 1)):
            ok, tail = release.cycle_check(r, ["infra/slay_my_stats/stack.py"])
        self.assertFalse(ok)
        self.assertIn("did not run", tail)

def spec_json(branch, **over):
    o = {"branch": branch, "summary": "s", "acceptance": ["the new thing shows"], "numbers": "none",
         "checks": [{"name": "c1", "path": "/u/{player}", "ready_when": "#ready",
                     "expect": [{"selector": ".new", "min": 1, "new": True}]}]}
    o.update(over)
    return json.dumps(o)


class Intent(Env):
    """Intent checks in `ready`, `merge`, `intent run`, the ship gates and mark_shipped. The browser, the server and the
    disposable worktrees are mocked (tools/test_intent_check.py runs the real runner)."""

    def setUp(self):
        super().setUp()
        import intent_check
        self.ic = intent_check
        self.calls = []
        self.serves = []   # the extra keywords each serve_local got (rederive, slug, label)
        self.verdicts = []   # Results returned by run_spec in order; default ok
        self.worktrees = []

        @contextlib.contextmanager
        def fake_wt(repo, ref, kind, say=print):
            self.worktrees.append((kind, ref))
            yield self.root / f"wt-{kind}"

        @contextlib.contextmanager
        def fake_serve(wt, players=(), **kw):
            self.serves.append(kw)
            yield "http://127.0.0.1:1"

        def fake_run(specs, url, **kw):
            self.calls.append((url, kw))
            return self.verdicts.pop(0) if self.verdicts else self.ic.Result(checks=sum(len(s["checks"]) for s in specs))
        for target, repl in ((release, {"intent_worktree": fake_wt}), (self.ic, {"serve_local": fake_serve, "run_spec": fake_run})):
            for k, v in repl.items():
                pp = mock.patch.object(target, k, v)
                pp.start()
                self.addCleanup(pp.stop)

    def ui_branch(self, name="feat/ui", spec=True, **over):
        files = {"js/new.js": "x"}
        if spec:
            files[self.ic.spec_path(name)] = spec_json(name, **over)
        return self.branch(name, files)

    def result(self, ok=True, inconclusive=False, lines=()):
        return self.ic.Result(ok=ok, inconclusive=inconclusive, failures=list(lines), checks=1)

    def test_ui_branch_without_a_spec_is_refused_with_the_path_and_an_example(self):
        self.ui_branch(spec=False)
        with self.assertRaises(release.Refused) as cm:
            self.ready("feat/ui")
        self.assertIn("intent-checks/feat-ui.json", str(cm.exception))
        self.assertIn('"new": true', str(cm.exception))
        self.assertEqual(self.state()["entries"], {})
        self.assertIn("UI change", self.out())

    def test_ready_refuses_a_ui_change_whose_numbers_are_missing_unknown_or_unchecked(self):
        figures = [{"page": "Run page", "figure": "Gold", "rules": ["gold_gained"]},
                   {"page": "Run page", "figure": "Luck", "open": "no rule yet"}]
        registry = {release.NUMBER_REGISTRY: json.dumps({"figures": figures})}
        for i, (numbers, said) in enumerate([(None, "does not say which numbers"),
                                             (["Run page | Gould"], "is not a figure (closest: Run page | Gold"),
                                             (["Run page | Luck"], "has no rule that checks it")]):
            name = f"feat/n{i}"
            spec = json.loads(spec_json(name))
            spec.pop("numbers")
            if numbers:
                spec["numbers"] = numbers
            self.branch(name, {"js/new.js": "x", self.ic.spec_path(name): json.dumps(spec), **registry})
            with self.assertRaises(release.Refused) as cm:
                self.ready(name)
            self.assertIn(said, str(cm.exception))
        self.assertEqual((self.state()["entries"], self.calls), ({}, []))   # refused before any build
        self.branch("feat/ok", {"js/new.js": "x", **registry,
                                self.ic.spec_path("feat/ok"): spec_json("feat/ok", numbers=["Run page | Gold"])})
        self.ready("feat/ok")
        self.assertIn("feat/ok", self.state()["entries"])

    def test_ui_branch_with_a_valid_spec_runs_branch_then_baseline_and_records_it(self):
        sha = self.ui_branch()
        self.ready("feat/ui")
        self.assertEqual([c[1].get("baseline", False) for c in self.calls], [False, True])
        self.assertEqual([w[0] for w in self.worktrees], ["branch", "baseline"])
        self.assertEqual(self.worktrees[0][1], sha)
        self.assertEqual(self.worktrees[1][1], sh(self.work, "git", "rev-parse", "origin/main"))
        it = self.state()["entries"]["feat/ui"]["intent"]
        self.assertEqual(it["spec_blob"], sh(self.work, "git", "rev-parse", f"{sha}:intent-checks/feat-ui.json"))
        self.assertEqual((it["local_ok_sha"], it["checks"]), (sha, ["c1"]))
        self.assertEqual(it["baseline_sha"], sh(self.work, "git", "rev-parse", "origin/main"))
        self.assertEqual(it["acceptance"], ["the new thing shows"])
        self.assertEqual([k.get("rederive") for k in self.serves], [False, False])  # a plain spec never re-derives

    def test_a_rederive_spec_asks_each_local_build_to_rederive_with_its_own_label(self):
        name = "feat/ui"
        spec = json.loads(spec_json(name))
        spec["rederive"] = True
        self.branch(name, {"js/new.js": "x", self.ic.spec_path(name): json.dumps(spec)})
        self.ready(name)
        self.assertEqual([k["reparse"] for k in self.serves], [[], []])
        self.assertEqual([(k["rederive"], k["label"], k["slug"]) for k in self.serves],
                         [(True, "branch", "feat-ui"), (True, "baseline", "feat-ui")])

    def test_a_failing_local_run_or_baseline_is_a_refusal_and_nothing_is_queued(self):
        self.ui_branch()
        self.verdicts = [self.result(False, lines=["boom"])]
        with self.assertRaisesRegex(release.Refused, "fails on the branch's own build"):
            self.ready("feat/ui")
        self.verdicts = [self.result(), self.result(False, True, ["inconclusive: never loaded"])]
        with self.assertRaisesRegex(release.Refused, "INCONCLUSIVE"):
            self.ready("feat/ui")
        self.assertEqual(self.state()["entries"], {})

    def test_an_invalid_spec_with_a_typo_is_refused_at_ready(self):
        name = "feat/ui"
        self.branch(name, {"js/new.js": "x", self.ic.spec_path(name): spec_json(name).replace('"summary"', '"sumary"')})
        with self.assertRaisesRegex(release.Refused, "unknown key 'sumary'"):
            self.ready(name)

    def test_a_non_ui_branch_needs_no_spec_and_a_present_one_is_validated_not_run(self):
        self.branch("docs-only", {"docs/a.md": "a"})
        self.ready("docs-only")
        self.assertNotIn("intent", self.state()["entries"]["docs-only"])
        self.assertIn("not a UI change", self.out())
        self.branch("quiet", {"docs/b.md": "b", "intent-checks/quiet.json": spec_json("quiet")})
        self.ready("quiet")
        self.assertEqual(self.calls, [])
        self.assertFalse(self.state()["entries"]["quiet"]["intent"]["ui"])
        self.branch("badquiet", {"docs/c.md": "c", "intent-checks/badquiet.json": "{}"})
        with self.assertRaisesRegex(release.Refused, "not a valid intent spec"):
            self.ready("badquiet")

    def test_two_branches_with_the_same_slug_are_refused(self):
        self.branch("feat/x", {"docs/a.md": "a"})
        self.ready("feat/x")
        self.branch("feat-x", {"docs/b.md": "b"})
        with self.assertRaisesRegex(release.Refused, "same intent spec file"):
            self.ready("feat-x")

    def test_mod_config_never_imports_intent_check_or_gates(self):
        self.branch("modfeat", {"js/new.js": "x"})
        with mock.patch.object(release, "settings", return_value=release.MOD), \
                mock.patch.object(release, "entry_check", return_value=(True, "")), \
                mock.patch.dict(sys.modules, {"intent_check": None}):
            self.ready("modfeat")
            rc, wt = self.merge()
            self.assertEqual(rc, 0, self.out())
            c = self.rel()
            self.assertNotIn("intent", c)
            self.assertTrue(release.check_ship(self.work, "gamma", c["tip"])[0])
            release.mark_shipped(self.work, "gamma", c["tip"], say=self.sayfn)
            self.assertNotIn("intent", self.rel())
        self.assertNotIn("INTENT", release.MOD)

    # ---- merge, gates, run, mark_shipped (non-UI branch with a spec: nothing slow to mock in ready) ----

    def spec_release(self, name="feat/s"):
        self.branch(name, {"docs/a.md": "a", self.ic.spec_path(name): spec_json(name)})
        self.ready(name)
        rc, wt = self.merge()
        self.assertEqual(rc, 0, self.out())
        return wt, self.rel()

    def test_merge_records_each_members_spec_blob_and_a_release_without_specs_has_none(self):
        wt, c = self.spec_release()
        self.assertEqual(list(c["intent"]["members"]), ["feat/s"])
        self.assertEqual(c["intent"]["results"], {})
        self.assertEqual(release.intent_state(c, "local", c["tip"]), "missing")

    def test_a_spec_that_differs_in_the_merged_tree_bounces_the_member(self):
        self.branch("feat/s", {"docs/a.md": "a", "intent-checks/feat-s.json": spec_json("feat/s")})
        self.ready("feat/s")
        orig = release.spec_blob
        with mock.patch.object(release, "spec_blob", lambda repo, ref, b: orig(repo, ref, b) + ("x" if ref == "HEAD" else "")):
            rc, wt = self.merge()
        self.assertEqual(rc, 1)
        self.assertIn("spec changed in merge", self.out())
        self.assertEqual(self.state()["entries"]["feat/s"]["state"], "bounced")

    def test_gamma_needs_a_passing_local_run_and_prod_a_passing_gamma_run(self):
        wt, c = self.spec_release()
        tip = c["tip"]
        ok, why = release.check_ship(self.work, "gamma", tip)
        self.assertFalse(ok)
        self.assertIn("release.py intent run local", why)
        self.assertEqual(release.cmd_intent_run(self.work, "local", worktree=wt, say=self.sayfn), 0, self.out())
        self.assertTrue(release.check_ship(self.work, "gamma", tip)[0])
        sh(wt, "git", "push", "-q", "-f", "origin", "HEAD:refs/heads/gamma")
        ok, why = release.check_ship(self.work, "prod", tip, tip[:7])
        self.assertFalse(ok)
        self.assertIn("release.py intent run gamma", why)
        with mock.patch.object(release, "served_sha", return_value=tip), mock.patch.object(self.ic, "gamma_cookie", return_value="c"):
            self.assertEqual(release.cmd_intent_run(self.work, "gamma", wait=0, say=self.sayfn), 0, self.out())
        self.assertEqual(self.calls[-1][0], "https://gamma.slay-my-stats.com")
        self.assertEqual(self.calls[-1][1]["cookie"], "c")
        self.assertTrue(release.check_ship(self.work, "prod", tip, tip[:7])[0])

    def test_a_failed_local_run_keeps_gamma_closed_and_a_new_tip_forgets_results(self):
        wt, c = self.spec_release()
        self.verdicts = [self.result(False, lines=["FAIL x"])]
        self.assertEqual(release.cmd_intent_run(self.work, "local", worktree=wt, say=self.sayfn), 1)
        self.assertFalse(release.check_ship(self.work, "gamma", c["tip"])[0])
        self.assertEqual(release.cmd_intent_run(self.work, "local", worktree=wt, say=self.sayfn), 0)
        self.assertTrue(release.check_ship(self.work, "gamma", c["tip"])[0])
        rc, _ = self.merge()
        self.assertEqual(self.rel()["intent"]["results"], {})

    def test_local_run_refuses_a_worktree_that_is_not_the_tip(self):
        wt, c = self.spec_release()
        sh(wt, "git", "checkout", "-q", "--detach", "origin/main")
        with self.assertRaisesRegex(release.Refused, "not the release tip"):
            release.cmd_intent_run(self.work, "local", worktree=wt, say=self.sayfn)

    def test_a_release_without_specs_records_na_and_passes(self):
        self.branch("plain", {"docs/a.md": "a"})
        self.ready("plain")
        rc, wt = self.merge()
        c = self.rel()
        self.assertEqual(release.cmd_intent_run(self.work, "local", worktree=wt, say=self.sayfn), 0)
        self.assertTrue(self.rel()["intent"]["results"]["local"]["na"])
        self.assertEqual(self.calls, [])
        self.assertTrue(release.check_ship(self.work, "gamma", c["tip"])[0])

    def test_a_stage_that_never_serves_the_tip_is_inconclusive_and_fails(self):
        wt, c = self.spec_release()
        release.cmd_intent_run(self.work, "local", worktree=wt, say=self.sayfn)
        with mock.patch.object(release, "served_sha", return_value="e" * 40):
            self.assertEqual(release.cmd_intent_run(self.work, "gamma", wait=0, say=self.sayfn), 1)
        r = self.rel()["intent"]["results"]["gamma"]
        self.assertFalse(r["ok"])
        self.assertTrue(r["inconclusive"])
        self.assertEqual(self.calls[-1][0], "http://127.0.0.1:1")   # no assertion ran against the stage

    def test_mark_shipped_sets_pending_and_only_an_ok_run_clears_it(self):
        wt, c = self.spec_release()
        tip = c["tip"]
        release.mark_shipped(self.work, "gamma", tip, say=self.sayfn)
        self.assertEqual(self.rel()["intent"]["pending"], "gamma")
        self.say.truncate(0), self.say.seek(0)
        release.cmd_status(self.work, say=self.sayfn)
        self.assertIn("gamma is deployed but not yet verified", self.out())
        with mock.patch.object(release, "served_sha", return_value=tip), mock.patch.object(self.ic, "gamma_cookie", return_value="c"):
            self.verdicts = [self.result(False, lines=["FAIL x"])]
            self.assertEqual(release.cmd_intent_run(self.work, "gamma", wait=0, say=self.sayfn), 1)
            self.assertEqual(self.rel()["intent"]["pending"], "gamma")
            self.assertEqual(release.cmd_intent_run(self.work, "gamma", wait=0, say=self.sayfn), 0)
        self.assertNotIn("pending", self.rel()["intent"])

    def test_prod_failure_cannot_undo_the_deploy_and_status_is_loud_until_it_passes(self):
        wt, c = self.spec_release()
        tip = c["tip"]
        release.mark_shipped(self.work, "prod", tip, say=self.sayfn)
        self.assertEqual(self.rel()["state"], "deployed")
        self.assertEqual(self.rel()["intent"]["pending"], "prod")
        with mock.patch.object(release, "served_sha", return_value=tip):
            self.verdicts = [self.result(False, lines=["FAIL x"])]
            self.assertEqual(release.cmd_intent_run(self.work, "prod", wait=0, say=self.sayfn), 1)
            self.assertEqual(self.rel()["state"], "deployed")
            self.assertTrue(self.rel()["intent"]["prod_failed"])
            self.say.truncate(0), self.say.seek(0)
            release.cmd_status(self.work, say=self.sayfn)
            self.assertIn("PROD IS DEPLOYED BUT NOT VERIFIED", self.out())
            self.assertEqual(release.cmd_intent_run(self.work, "prod", wait=0, say=self.sayfn), 0)   # resume, no redeploy
        self.assertNotIn("prod_failed", self.rel()["intent"])
        self.assertNotIn("pending", self.rel()["intent"])
        self.assertEqual(self.calls[-1][0], "https://slay-my-stats.com")
        self.assertIsNone(self.calls[-1][1].get("cookie"))

    def undone_release(self):
        wt, c = self.spec_release()
        sh(wt, "git", "push", "-q", "origin", "HEAD:refs/heads/gamma")
        self.branch("feat/k", {"docs/k.md": "k", self.ic.spec_path("feat/k"): spec_json("feat/k")})
        self.ready("feat/k")
        rc, wt = self.merge("feat/s", "feat/k")
        sh(wt, "git", "push", "-q", "origin", "HEAD:refs/heads/gamma")
        self.assertEqual(release.cmd_undo(self.work, ["feat/s"], keep=["feat/k"], worktree=wt, say=self.sayfn), 0,
                         self.out())
        return wt, self.rel()

    def test_an_undo_runs_the_undone_spec_in_baseline_mode_and_the_kept_one_normally(self):
        wt, c = self.undone_release()
        self.assertEqual((list(c["intent"]["members"]), list(c["intent"]["undone"])), (["feat/k"], ["feat/s"]))
        self.assertIn("release.py intent run local", release.check_ship(self.work, "gamma", c["tip"])[1])
        self.calls.clear()
        self.assertEqual(release.cmd_intent_run(self.work, "local", worktree=wt, say=self.sayfn), 0, self.out())
        self.assertEqual([k["baseline"] for _, k in self.calls], [False, True])
        self.assertEqual(self.rel()["intent"]["results"]["local"]["checks"], 2)
        self.assertTrue(release.check_ship(self.work, "gamma", c["tip"])[0])
        sh(wt, "git", "push", "-q", "origin", "HEAD:refs/heads/gamma")
        self.calls.clear()
        with mock.patch.object(release, "served_sha", return_value=c["tip"]), \
                mock.patch.object(self.ic, "gamma_cookie", return_value="c"):
            self.assertEqual(release.cmd_intent_run(self.work, "gamma", wait=0, say=self.sayfn), 0, self.out())
        self.assertEqual([k["baseline"] for _, k in self.calls], [False, True])
        self.assertTrue(release.check_ship(self.work, "prod", c["tip"], c["tip"][:7])[0])

    def test_an_undo_with_no_kept_spec_is_not_na_and_no_verdict_blocks_for_a_person(self):
        wt, c = self.spec_release()
        sh(wt, "git", "push", "-q", "origin", "HEAD:refs/heads/gamma")
        release.cmd_undo(self.work, ["feat/s"], worktree=wt, say=self.sayfn)
        c = self.rel()
        self.assertEqual(release.intent_state(c, "local", c["tip"]), "missing")
        self.verdicts = [self.result(False, True, ["inconclusive: never loaded"])]
        self.assertEqual(release.cmd_intent_run(self.work, "local", worktree=wt, say=self.sayfn), 1)
        self.assertIn("a person has to look", self.out())
        self.assertFalse(release.check_ship(self.work, "gamma", c["tip"])[0])

    def test_status_prints_the_agreed_criteria_and_check_names_next_to_the_entry(self):
        self.branch("feat/s", {"docs/a.md": "a", "intent-checks/feat-s.json": spec_json("feat/s")})
        self.ready("feat/s")
        release.cmd_status(self.work, say=self.sayfn)
        self.assertIn("intent: 1 checks: c1", self.out())
        self.assertIn("agreed: the new thing shows", self.out())


if __name__ == "__main__":
    unittest.main()
