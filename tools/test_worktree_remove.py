"""Tests for tools/worktree_remove.py: python -m unittest tools.test_worktree_remove

All paths are temp dirs; junctions only ever point at the temp "main" checkout.
"""
import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import worktree_remove as wr  # noqa: E402


def sh(*a, cwd):
    subprocess.run(a, cwd=cwd, check=True, capture_output=True)


def junction(link, target):
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                   check=True, capture_output=True)


@unittest.skipUnless(sys.platform == "win32", "needs mklink /J")
class WorktreeRemoveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """Build the fixture world once; each test gets its own copy of it."""
        cls._tpl_tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._tpl_tmp.cleanup)
        tpl = Path(cls._tpl_tmp.name).resolve()
        origin, main, wt = tpl / "origin.git", tpl / "main", tpl / "wt"
        # An empty template keeps the sample hooks out of every per-test copy.
        notpl = tpl / "no-template"
        notpl.mkdir()
        sh("git", "init", f"--template={notpl}", "--bare", str(origin), cwd=tpl)
        sh("git", "init", f"--template={notpl}", "-b", "gamma", str(main), cwd=tpl)
        for k, v in (("user.email", "t@t"), ("user.name", "t")):
            sh("git", "config", k, v, cwd=main)
        (main / "a.txt").write_text("a")
        (main / "tools").mkdir()
        (main / "tools" / "deploy.py").write_text(
            'BAKED_ART_DIRS = ("card_final",)\n', encoding="utf-8")
        shutil.copy(Path(wr.__file__), main / "tools" / "worktree_remove.py")
        sh("git", "add", ".", cwd=main)
        sh("git", "commit", "-m", "init", cwd=main)
        sh("git", "remote", "add", "origin", str(origin), cwd=main)
        sh("git", "push", "origin", "gamma", cwd=main)
        sh("git", "fetch", "origin", cwd=main)
        art = main / "card_final"
        art.mkdir()
        for i in range(5):
            (art / f"{i}.png").write_text("x")
        sh("git", "worktree", "add", "-b", "topic", str(wt), "origin/gamma", cwd=main)
        cls._tpl = tpl

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name).resolve()
        shutil.copytree(self._tpl, tmp, dirs_exist_ok=True)
        # Re-point the absolute paths git recorded in the template.
        for f in (tmp / "main" / ".git" / "config", tmp / "wt" / ".git",
                  tmp / "main" / ".git" / "worktrees" / "wt" / "gitdir"):
            text = f.read_text(encoding="utf-8")
            for old, new in ((self._tpl.as_posix(), tmp.as_posix()),
                             (str(self._tpl), str(tmp)),
                             (str(self._tpl).replace("\\", "\\\\"),
                              str(tmp).replace("\\", "\\\\"))):
                text = text.replace(old, new)
            f.unlink()  # .git may be hidden/read-only
            f.write_text(text, encoding="utf-8")
        self.main, self.wt = tmp / "main", tmp / "wt"
        self.art = self.main / "card_final"
        old = os.getcwd()
        os.chdir(self.main)
        self.addCleanup(os.chdir, old)
        self.tmp = tmp

    def set_base_deploy(self, text):
        """Commit a new tools/deploy.py to origin/gamma (the base ref)."""
        (self.main / "tools" / "deploy.py").write_text(text, encoding="utf-8")
        sh("git", "commit", "-am", "deploy", cwd=self.main)
        sh("git", "push", "origin", "gamma", cwd=self.main)

    def run_capture(self, *a):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = wr.main([str(x) for x in a])
        return rc, out.getvalue(), err.getvalue()

    def run_rm(self, path, *flags):
        return wr.main([str(path), *flags])

    def test_nested_junction_target_survives(self):
        deep = self.wt / "local_data" / "deep"
        deep.mkdir(parents=True)
        junction(deep / "card_final", self.art)
        self.assertEqual(self.run_rm(self.wt), 0)
        self.assertFalse(self.wt.exists())
        self.assertEqual(len(list(self.art.iterdir())), 5)

    def test_dirty_refused(self):
        (self.wt / "new.txt").write_text("x")
        self.assertEqual(self.run_rm(self.wt), wr.EXIT_REFUSED)
        self.assertTrue(self.wt.exists())

    def test_unmerged_refused(self):
        (self.wt / "n.txt").write_text("x")
        sh("git", "add", ".", cwd=self.wt)
        sh("git", "commit", "-m", "wip", cwd=self.wt)
        self.assertEqual(self.run_rm(self.wt), wr.EXIT_REFUSED)
        self.assertTrue(self.wt.exists())

    def test_main_refused(self):
        self.assertEqual(self.run_rm(self.main), wr.EXIT_REFUSED)

    def test_script_inside_target_refused(self):
        own = str(self.wt / "tools" / "worktree_remove.py")
        with mock.patch.object(wr, "__file__", own):
            self.assertEqual(self.run_rm(self.wt), wr.EXIT_REFUSED)
        self.assertTrue(self.wt.exists())

    def test_cwd_inside_target_refused(self):
        (self.wt / "sub").mkdir()
        os.chdir(self.wt / "sub")
        self.assertEqual(self.run_rm(self.wt), wr.EXIT_REFUSED)
        os.chdir(self.main)
        self.assertTrue(self.wt.exists())

    def test_sibling_with_shared_prefix_not_inside(self):
        self.assertFalse(wr.inside(str(self.wt) + "-other", self.wt))
        self.assertTrue(wr.inside(self.wt / "tools" / "x.py", self.wt))

    def test_guard_catches_drop(self):
        def bad(path, cwd):
            (self.art / "0.png").unlink()
        with mock.patch.object(wr, "remove_tree_step", bad):
            self.assertEqual(self.run_rm(self.wt), wr.EXIT_LOSS)


    def _patched(self, fn):
        return mock.patch.object(wr, "remove_tree_step", fn)

    def test_swap_to_junction_mid_walk(self):
        (self.wt / "sub").mkdir()
        (self.wt / "sub" / "f.txt").write_text("x")
        orig = wr._hook

        def swap(path):
            if path.endswith("sub"):
                shutil.rmtree(path)
                junction(path, self.art)
        with mock.patch.object(wr, "_hook", swap):
            rc = self.run_rm(self.wt, "--force-dirty")
        self.assertEqual(rc, 0)
        self.assertEqual(len(list(self.art.iterdir())), 5)
        self.assertFalse(self.wt.exists())

    def test_ancestor_swapped_after_listing(self):
        (self.wt / "sub").mkdir()
        (self.wt / "sub" / "0.png").write_text("x")
        (self.wt / "sub" / "1.png").write_text("x")

        def swap(path):
            if path.replace("\\", "/").endswith("sub/0.png") and (self.wt / "sub").is_dir()                     and not wr.is_link(str(self.wt / "sub")):
                shutil.rmtree(self.wt / "sub")
                junction(self.wt / "sub", self.art)
        with mock.patch.object(wr, "_hook", swap):
            rc = self.run_rm(self.wt, "--force-dirty")
        self.assertEqual(rc, wr.EXIT_REFUSED)
        self.assertEqual(len(list(self.art.iterdir())), 5)

    def test_local_data_deep_loss_detected(self):
        f = self.main / "local_data" / "users" / "valuable.txt"
        f.parent.mkdir(parents=True)
        f.write_text("v")

        def bad(path, cwd):
            f.unlink()
        with self._patched(bad):
            self.assertEqual(self.run_rm(self.wt), wr.EXIT_LOSS)

    def test_loss_reported_even_when_removal_raises(self):
        def bad(path, cwd):
            (self.art / "1.png").unlink()
            raise RuntimeError("boom")
        with self._patched(bad):
            self.assertEqual(self.run_rm(self.wt), wr.EXIT_LOSS)

    def test_truncated_file_detected(self):
        def bad(path, cwd):
            (self.art / "2.png").write_text("")
        with self._patched(bad):
            self.assertEqual(self.run_rm(self.wt), wr.EXIT_LOSS)

    def test_grown_file_is_a_note_not_a_loss(self):
        real = wr.remove_tree_step

        def grow(path, cwd):
            with open(self.art / "3.png", "a") as f:
                f.write("more")
            real(path, cwd)
        with self._patched(grow):
            rc, out, err = self.run_capture(self.wt)
        self.assertEqual(rc, 0)
        self.assertIn("changed by another process during the removal, not a loss", out)
        self.assertNotIn("FILE LOSS", err + out)
        self.assertFalse(self.wt.exists())

    def test_deleted_file_is_loss(self):
        def bad(path, cwd):
            (self.art / "4.png").unlink()
        with self._patched(bad):
            rc, out, err = self.run_capture(self.wt)
        self.assertEqual(rc, wr.EXIT_LOSS)
        self.assertIn("FILE LOSS", err)

    def test_shrunk_file_is_loss(self):
        (self.art / "0.png").write_text("xxxx")
        def bad(path, cwd):
            (self.art / "0.png").write_text("x")
        with self._patched(bad):
            rc, out, err = self.run_capture(self.wt)
        self.assertEqual(rc, wr.EXIT_LOSS)
        self.assertIn("FILE LOSS", err)

    def test_tracked_file_replaced_by_junction_is_dirty(self):
        os.remove(self.wt / "a.txt")
        junction(self.wt / "a.txt", self.art)
        self.assertEqual(self.run_rm(self.wt), wr.EXIT_REFUSED)
        self.assertTrue(self.wt.exists())
        self.assertEqual(len(list(self.art.iterdir())), 5)

    def test_inspection_error_refuses(self):
        (self.wt / "bad.txt").write_text("x")
        real = os.lstat

        def lstat(path, *a, **k):
            if str(path).endswith("bad.txt"):
                raise PermissionError("denied")
            return real(path, *a, **k)
        with mock.patch.object(wr.os, "lstat", lstat):
            rc = self.run_rm(self.wt, "--force-dirty")
        self.assertEqual(rc, wr.EXIT_REFUSED)
        self.assertTrue(self.wt.exists())

    # --- script-inside-target regression, art dir list, verification, cwd guard

    def test_subprocess_script_inside_target_refused(self):
        script = self.wt / "tools" / "worktree_remove.py"
        self.assertTrue(script.exists())
        r = subprocess.run([sys.executable, str(script), str(self.wt)], cwd=self.main,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, wr.EXIT_REFUSED, r.stdout + r.stderr)
        self.assertIn("REFUSED", r.stdout)
        self.assertIn("this script is inside it", r.stdout)
        self.assertNotIn("!!!!!!", r.stdout + r.stderr)
        self.assertTrue(script.exists())
        self.assertEqual(len(list(self.art.iterdir())), 5)

    def test_subprocess_script_from_main_copy_removes_cleanly(self):
        script = self.main / "tools" / "worktree_remove.py"
        r = subprocess.run([sys.executable, str(script), str(self.wt)], cwd=self.main,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("removed", r.stdout)
        self.assertNotIn("!!!!!!", r.stdout + r.stderr)
        self.assertFalse(self.wt.exists())
        self.assertEqual(len(list(self.art.iterdir())), 5)
        self.assertTrue((self.main / "a.txt").exists())

    def test_subprocess_script_from_other_worktree_removes_cleanly(self):
        other = self.tmp / "wt-other"
        sh("git", "worktree", "add", "-b", "topic4", str(other), "origin/gamma", cwd=self.main)
        script = other / "tools" / "worktree_remove.py"
        r = subprocess.run([sys.executable, str(script), str(self.wt)], cwd=self.main,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("!!!!!!", r.stdout + r.stderr)
        self.assertFalse(self.wt.exists())
        self.assertTrue(other.exists())

    def test_multiple_targets_script_outside_both(self):
        wt2 = self.tmp / "wt2"
        sh("git", "worktree", "add", "-b", "topic2", str(wt2), "origin/gamma", cwd=self.main)
        script = self.main / "tools" / "worktree_remove.py"
        r = subprocess.run([sys.executable, str(script), str(self.wt), str(wt2)],
                           cwd=self.main, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("!!!!!!", r.stdout + r.stderr)
        self.assertFalse(self.wt.exists())
        self.assertFalse(wt2.exists())
        self.assertEqual(len(list(self.art.iterdir())), 5)

    def test_malformed_art_dirs_refuse(self):
        for text in ("BAKED_ART_DIRS = (\n", "X = 1\n", "BAKED_ART_DIRS = ()\n",
                     'BAKED_ART_DIRS = ("../x",)\n', 'BAKED_ART_DIRS = ("C:/x",)\n',
                     'BAKED_ART_DIRS = ("/x",)\n', "BAKED_ART_DIRS = (1,)\n",
                     "BAKED_ART_DIRS = foo()\n"):
            with self.subTest(text=text):
                self.set_base_deploy(text)
                rc, out, err = self.run_capture(self.wt)
                self.assertEqual(rc, wr.EXIT_REFUSED, out + err)
                self.assertTrue(self.wt.exists())
                self.assertEqual(len(list(self.art.iterdir())), 5)

    def test_missing_deploy_file_at_base_refuses(self):
        sh("git", "rm", "-q", "tools/deploy.py", cwd=self.main)
        sh("git", "commit", "-m", "rm", cwd=self.main)
        sh("git", "push", "origin", "gamma", cwd=self.main)
        rc, out, err = self.run_capture(self.wt)
        self.assertEqual(rc, wr.EXIT_REFUSED)
        self.assertTrue(self.wt.exists())

    def test_missing_baked_dir_refuses(self):
        shutil.rmtree(self.art)
        rc, out, err = self.run_capture(self.wt)
        self.assertEqual(rc, wr.EXIT_REFUSED, out + err)
        self.assertIn("missing", out)
        self.assertTrue(self.wt.exists())

    def _failing_after(self):
        real = wr.snapshot
        calls = []

        def snap(*a, **k):
            calls.append(1)
            if len(calls) > 1:
                raise RuntimeError("snap broke")
            return real(*a, **k)
        return mock.patch.object(wr, "snapshot", snap)

    def test_after_snapshot_failure_is_not_reported_as_loss(self):
        with self._failing_after():
            rc, out, err = self.run_capture(self.wt)
        self.assertEqual(rc, wr.EXIT_LOSS)
        self.assertIn("CANNOT VERIFY MAIN CHECKOUT AFTER REMOVAL", err)
        self.assertIn("snap broke", err)
        self.assertNotIn("FILE LOSS", err + out)

    def test_after_snapshot_failure_with_removal_error(self):
        def bad(path, cwd):
            raise RuntimeError("sharing violation")
        with self._failing_after(), self._patched(bad):
            rc, out, err = self.run_capture(self.wt)
        self.assertEqual(rc, wr.EXIT_LOSS)
        self.assertIn("CANNOT VERIFY", err)
        self.assertIn("sharing violation", err)
        self.assertIn("partially removed", err)
        self.assertNotIn("FILE LOSS", err + out)

    def test_loss_banner_with_removal_error_mentions_partial(self):
        def bad(path, cwd):
            (self.art / "1.png").unlink()
            raise RuntimeError("boom")
        with self._patched(bad):
            rc, out, err = self.run_capture(self.wt)
        self.assertEqual(rc, wr.EXIT_LOSS)
        self.assertIn("FILE LOSS IN MAIN CHECKOUT", err)
        self.assertNotIn("CANNOT VERIFY", err)
        self.assertIn("partially removed", err)

    def test_removal_error_only_says_partial(self):
        def bad(path, cwd):
            raise RuntimeError("sharing violation")
        with self._patched(bad):
            rc, out, err = self.run_capture(self.wt)
        self.assertEqual(rc, wr.EXIT_REFUSED)
        self.assertIn("partially removed", out)

    def test_cwd_inside_target_refused_incl_dry_run(self):
        (self.wt / "sub").mkdir()
        for cwd in (self.wt, self.wt / "sub"):
            for flags in ((), ("--dry-run",)):
                with self.subTest(cwd=cwd.name, flags=flags):
                    os.chdir(cwd)
                    rc, out, err = self.run_capture(self.wt, "--force-dirty", *flags)
                    self.assertEqual(rc, wr.EXIT_REFUSED, out + err)
                    self.assertIn("current folder", out)
                    self.assertTrue((self.wt / "a.txt").exists())
        os.chdir(self.main)

    def test_cwd_in_other_worktree_with_shared_prefix_is_not_refused(self):
        other = self.tmp / "wt-other"
        sh("git", "worktree", "add", "-b", "topic3", str(other), "origin/gamma", cwd=self.main)
        os.chdir(other)
        rc, out, err = self.run_capture(self.wt, "--dry-run")
        self.assertEqual(rc, 0, out + err)
        os.chdir(self.main)

    # --- Sol round 1

    def test_interrupt_still_verifies_then_reraises(self):
        real = wr.snapshot
        calls = []

        def snap(*a, **k):
            calls.append(1)
            return real(*a, **k)

        def bad(path, cwd):
            raise KeyboardInterrupt()
        with mock.patch.object(wr, "snapshot", snap), self._patched(bad):
            with self.assertRaises(KeyboardInterrupt):
                self.run_capture(self.wt)
        self.assertEqual(len(calls), 2)

    def test_interrupt_with_loss_reports_loss(self):
        def bad(path, cwd):
            (self.art / "1.png").unlink()
            raise KeyboardInterrupt()
        with self._patched(bad):
            rc, out, err = self.run_capture(self.wt)
        self.assertEqual(rc, wr.EXIT_LOSS)
        self.assertIn("FILE LOSS", err)

    def test_optional_root_states(self):
        dirs = ("card_final",)
        self.assertEqual(wr.plan_roots(self.main, dirs), ("card_final",))
        (self.main / "local_data").mkdir()
        self.assertEqual(wr.plan_roots(self.main, dirs), ("card_final", "local_data"))
        real = os.stat

        def stat(path, *a, **k):
            if str(path).endswith("local_data"):
                raise PermissionError("denied")
            return real(path, *a, **k)
        with mock.patch.object(wr.os, "stat", stat):
            with self.assertRaises(RuntimeError):
                wr.plan_roots(self.main, dirs)
        (self.main / "local_data").rmdir()
        (self.main / "encounter_art").write_text("a file")
        with self.assertRaises(RuntimeError):
            wr.plan_roots(self.main, dirs)

    def test_inaccessible_optional_root_refuses_run(self):
        (self.main / "local_data").mkdir()
        real = os.stat

        def stat(path, *a, **k):
            if str(path).endswith("local_data"):
                raise PermissionError("denied")
            return real(path, *a, **k)
        with mock.patch.object(wr.os, "stat", stat):
            rc, out, err = self.run_capture(self.wt)
        self.assertEqual(rc, wr.EXIT_REFUSED)
        self.assertTrue(self.wt.exists())

    def test_directories_recorded_as_presence_only(self):
        d = self.art / "sub"
        d.mkdir()
        (d / "f.png").write_text("x")
        inv = wr.inventory(self.art)
        self.assertEqual(inv["card_final/sub"], ("dir",))
        self.assertEqual(len(inv["card_final/sub/f.png"]), 2)

    def test_nested_target_under_excluded_folder_removes_cleanly(self):
        nested = self.main / "local_data" / "feedback" / "worktrees" / "wt"
        nested.parent.mkdir(parents=True)
        (self.main / "local_data" / "feedback" / "keep.txt").write_text("k")
        sh("git", "worktree", "add", "-b", "nested", str(nested), "origin/gamma", cwd=self.main)
        rc, out, err = self.run_capture(nested)
        self.assertEqual(rc, 0, out + err)
        self.assertNotIn("!!!!!!", err)
        self.assertFalse(nested.exists())

    def test_a_ready_export_removed_meanwhile_is_not_a_loss(self):
        f = self.main / "local_data" / "ready-builds" / "abc1234-1" / "run.py"
        f.parent.mkdir(parents=True)
        f.write_text("x")
        with mock.patch.object(wr, "_hook", lambda path: f.unlink(missing_ok=True)):
            rc, out, err = self.run_capture(self.wt)
        self.assertFalse(f.exists())
        self.assertEqual(rc, 0, out + err)
        self.assertNotIn("!!!!!!", err)

    def shrink_during_removal(self, rel):
        f = self.main / rel
        f.parent.mkdir(parents=True)
        f.write_text("a long first version")
        with mock.patch.object(wr, "_hook", lambda path: f.write_text("x")):
            rc, out, err = self.run_capture(self.wt)
        self.assertEqual(f.read_text(), "x")
        return rc, out, err

    def test_the_live_progress_feed_shrinking_is_not_a_loss(self):
        rc, out, err = self.shrink_during_removal("local_data/progress/feed.json")
        self.assertEqual(rc, 0, out + err)
        self.assertNotIn("!!!!!!", err)

    def test_a_file_shrinking_elsewhere_in_local_data_is_a_loss(self):
        rc, out, err = self.shrink_during_removal("local_data/progress-notes/x.json")
        self.assertEqual(rc, wr.EXIT_LOSS, out + err)
        self.assertIn("progress-notes/x.json", err)

    def test_target_inside_the_progress_folder_refused(self):
        target = self.main / "local_data" / "progress" / "x"
        self.assertIn("protected", wr.protected_conflict(target, self.main, ("card_final",)))

    def test_target_inside_protected_root_refused(self):
        nested = self.main / "card_final" / "wt"
        sh("git", "worktree", "add", "-b", "nested2", str(nested), "origin/gamma", cwd=self.main)
        rc, out, err = self.run_capture(nested)
        self.assertEqual(rc, wr.EXIT_REFUSED, out + err)
        self.assertIn("protected", out)
        self.assertTrue(nested.exists())

    def test_protected_conflict_when_target_contains_root(self):
        self.assertIn("contains", wr.protected_conflict(self.tmp, self.main, ("card_final",)))
        self.assertIsNone(wr.protected_conflict(self.wt, self.main, ("card_final",)))
        self.assertIsNone(wr.protected_conflict(
            self.main / "local_data" / "worktrees" / "x", self.main, ("card_final",)))

    def test_excluded_folder_junction_into_art_does_not_exempt(self):
        ld = self.main / "local_data"
        ld.mkdir(exist_ok=True)
        link = ld / "worktrees"
        if link.exists():
            self.skipTest("fixture already has local_data/worktrees")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(self.main / "card_final")],
                       check=True, capture_output=True)
        try:
            target = (link / "x").resolve()  # lands in card_final
            self.assertIn("protected", wr.protected_conflict(target, self.main, ("card_final",)))
        finally:
            os.rmdir(link)

    def test_validator_rejects_dot_space_names(self):
        for bad in (". ", ".. ", "...", " card_final", "card_final ", "a/b", ".", ".."):
            self.assertFalse(wr._safe_rel_name(bad), repr(bad))
        self.assertTrue(wr._safe_rel_name("card_final"))

    def test_toplevel_mismatch_refused(self):
        real = wr.git

        def fake(args, cwd=None, check=True):
            if args[:2] == ["rev-parse", "--show-toplevel"]:
                return subprocess.CompletedProcess(args, 0, stdout=str(self.main) + "\n", stderr="")
            return real(args, cwd=cwd, check=check)
        with mock.patch.object(wr, "git", fake):
            rc, out, err = self.run_capture(self.wt)
        self.assertEqual(rc, wr.EXIT_REFUSED)
        self.assertIn("top-level", out)
        self.assertTrue(self.wt.exists())

    def test_art_dir_names_must_be_single_top_level(self):
        for text in ('BAKED_ART_DIRS = ("a/b",)\n', 'BAKED_ART_DIRS = ("a\\\\b",)\n',
                     'BAKED_ART_DIRS = ("..",)\n', 'BAKED_ART_DIRS = (".",)\n'):
            with self.subTest(text=text):
                self.set_base_deploy(text)
                rc, out, err = self.run_capture(self.wt)
                self.assertEqual(rc, wr.EXIT_REFUSED, out + err)
                self.assertTrue(self.wt.exists())


if __name__ == "__main__":
    unittest.main()
