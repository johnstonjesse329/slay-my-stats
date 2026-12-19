"""python tools/test_recovery_patches.py"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import recovery_patches as rp  # noqa: E402

BROKEN_CRASH = ('[LibraryImport("libc", EntryPoint = "sigaction", SetLastError = true)]\n'
                'private static extern unsafe int SigAction(int s, byte* a, byte* o);\n'
                '[LibraryImport("libc", EntryPoint = "sigaltstack", SetLastError = true)]\n'
                'private static extern unsafe int SigAltStack(byte* a, byte* o);\n')
# Real text from a GDRE recovery: the LibraryImport generator's output.
WRAPPER_CRASH = (
    '\t[DllImport("libc", EntryPoint = "sigaction", SetLastError = true)]\n'
    '\t[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "9.0.12.31616")]\n'
    '\t[SkipLocalsInit]\n'
    '\tprivate unsafe static int SigAction(int signal, byte* action, byte* oldAction)\n'
    '\t{\n'
    '\t\tMarshal.SetLastSystemError(0);\n'
    '\t\tint result = __PInvoke(signal, action, oldAction);\n'
    '\t\tint lastSystemError = Marshal.GetLastSystemError();\n'
    '\t\tMarshal.SetLastPInvokeError(lastSystemError);\n'
    '\t\treturn result;\n'
    '\t\t[DllImport("libc", EntryPoint = "sigaction", ExactSpelling = true)]\n'
    '\t\tstatic extern unsafe int __PInvoke(int __signal_native, byte* __action_native, byte* __oldAction_native);\n'
    '\t}\n'
    '\n'
    '\t[DllImport("libc", EntryPoint = "sigaltstack", SetLastError = true)]\n'
    '\t[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "9.0.12.31616")]\n'
    '\t[SkipLocalsInit]\n'
    '\tprivate unsafe static int SigAltStack(byte* stack, byte* oldStack)\n'
    '\t{\n'
    '\t\tMarshal.SetLastSystemError(0);\n'
    '\t\tint result = __PInvoke(stack, oldStack);\n'
    '\t\treturn result;\n'
    '\t\t[DllImport("libc", EntryPoint = "sigaltstack", ExactSpelling = true)]\n'
    '\t\tstatic extern unsafe int __PInvoke(byte* __stack_native, byte* __oldStack_native);\n'
    '\t}\n'
    '}\n')
BROKEN_MOD = ('return (from p in list2.Where<(string, string)>(((string, string) p) => '
              'p.Path.Length > 1).DistinctBy<(string, string), string>(((string, string) p) => p.Path)\n'
              '\torderby p.Path.Length descending\n')


def tree(root, crash, mod):
    for rel, text in (("src/Core/Debug/CrashSignalHandlers.cs", crash),
                      ("src/Core/Modding/ModStorage.cs", mod)):
        p = Path(root) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


class PatchTest(unittest.TestCase):
    def test_patches_then_idempotent(self):
        with tempfile.TemporaryDirectory() as t:
            tree(t, BROKEN_CRASH, BROKEN_MOD)
            self.assertEqual(set(rp.apply_patches(t).values()), {"patched"})
            crash = (Path(t) / rp.PATCHES[0][0]).read_text()
            self.assertNotIn("LibraryImport", crash)
            self.assertEqual(crash.count("[DllImport("), 2)
            mod = (Path(t) / rp.PATCHES[1][0]).read_text()
            self.assertNotIn("(string, string)", mod)
            self.assertIn("(string Path, string Label) p", mod)
            self.assertEqual(set(rp.apply_patches(t).values()), {"applied"})

    def test_wrapper_form_patched_then_applied(self):
        with tempfile.TemporaryDirectory() as t:
            tree(t, WRAPPER_CRASH, BROKEN_MOD)
            self.assertEqual(rp.apply_patches(t)["src/Core/Debug/CrashSignalHandlers.cs"], "patched")
            crash = (Path(t) / rp.PATCHES[0][0]).read_text()
            self.assertNotIn("GeneratedCode", crash)
            self.assertNotIn("__PInvoke", crash)
            self.assertNotIn("SkipLocalsInit", crash)
            self.assertIn('[DllImport("libc", EntryPoint = "sigaction", SetLastError = true)]\n'
                          '\tprivate static extern unsafe int SigAction(int signal, byte* action, '
                          'byte* oldAction);', crash)
            self.assertIn('private static extern unsafe int SigAltStack(byte* stack, byte* oldStack);',
                          crash)
            self.assertTrue(crash.endswith("}\n"))
            self.assertEqual(set(rp.apply_patches(t).values()), {"applied"})

    def test_hybrid_libraryimport_wrapper_patched(self):
        hybrid = WRAPPER_CRASH.replace("[DllImport(\"libc\", EntryPoint = \"sigaction\", SetLast",
                                       "[LibraryImport(\"libc\", EntryPoint = \"sigaction\", SetLast")
        hybrid = hybrid.replace("[DllImport(\"libc\", EntryPoint = \"sigaltstack\", SetLast",
                                "[LibraryImport(\"libc\", EntryPoint = \"sigaltstack\", SetLast")
        self.assertIn("[LibraryImport(", hybrid)
        with tempfile.TemporaryDirectory() as t:
            tree(t, hybrid, BROKEN_MOD)
            self.assertEqual(rp.apply_patches(t)["src/Core/Debug/CrashSignalHandlers.cs"], "patched")
            crash = (Path(t) / rp.PATCHES[0][0]).read_text()
            self.assertNotIn("LibraryImport", crash)
            self.assertNotIn("__PInvoke", crash)
            self.assertEqual(crash.count("private static extern unsafe int"), 2)

    def test_wrapper_form_is_not_taken_for_fixed(self):
        with tempfile.TemporaryDirectory() as t:
            tree(t, WRAPPER_CRASH, BROKEN_MOD)
            import re
            self.assertIsNone(re.search(rp.PATCHES[0][3], WRAPPER_CRASH))

    def test_fails_loudly_when_source_changed(self):
        with tempfile.TemporaryDirectory() as t:
            tree(t, "class X {}\n", BROKEN_MOD)
            with self.assertRaises(rp.PatchError):
                rp.apply_patches(t)

    def test_unknown_dllimport_form_fails(self):
        with tempfile.TemporaryDirectory() as t:
            tree(t, '[DllImport("libc", EntryPoint = "x")]\nprivate int X() { return 1; }\n',
                 BROKEN_MOD)
            with self.assertRaises(rp.PatchError):
                rp.apply_patches(t)

    def test_missing_file_fails(self):
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaises(rp.PatchError):
                rp.apply_patches(t)


if __name__ == "__main__":
    unittest.main()
