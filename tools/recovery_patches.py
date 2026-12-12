"""Hand fixes the decompiled game source needs before `dotnet build` works.

GDRE's decompile of the game's C# does not always compile. The v0.115.0 refresh needed three
fixes in pck_recover_full/, and a fresh recovery wipes them, so they live here and
export_game_data.py applies them before building:

  * CrashSignalHandlers.cs: the two libc P/Invokes come out as [LibraryImport] on non-partial
    methods (SYSLIB1050); the plain [DllImport] form is what they were.
  * ModStorage.cs: a lambda over a named tuple comes out with unnamed `(string, string)`
    parameters, so `p.Path` is CS1061; the names are restored.

Each patch is keyed by a pattern, not a line number. A patch is "applied" (nothing to do),
"patched" (rewritten now) or an error: if neither the broken nor the fixed form is found the
game source changed and the patch must be revisited, so the refresh stops instead of building
something stale.

    python tools/recovery_patches.py [recovery-dir]
"""
import re
import sys
from pathlib import Path

# (file, broken-form regex, replacement, fixed-form regex). Applied to the whole file text.
PATCHES = [
    ("src/Core/Debug/CrashSignalHandlers.cs",
     r"\[LibraryImport\(", "[DllImport(", r"\[DllImport\(\"libc\""),
    ("src/Core/Modding/ModStorage.cs",
     r"(?m)^(?P<line>.*\bp\.Path\.Length > 1.*)$", None, r"\(string Path, string Label\)"),
]


class PatchError(RuntimeError):
    pass


def _fix_modstorage(m):
    return m.group("line").replace("(string, string)", "(string Path, string Label)")


def apply_patches(recovery, patches=PATCHES):
    """Apply every patch under `recovery`; return {file: 'patched' | 'applied'}."""
    recovery = Path(recovery)
    result = {}
    for rel, broken, repl, fixed in patches:
        path = recovery / rel
        if not path.exists():
            raise PatchError(f"{rel}: not found under {recovery}")
        text = path.read_bytes().decode("utf-8")
        has_broken = re.search(broken, text) is not None
        if has_broken:
            new = re.sub(broken, repl if repl is not None else _fix_modstorage, text)
            if new == text or not re.search(fixed, new):
                if re.search(fixed, text) and new == text:
                    result[rel] = "applied"
                    continue
                raise PatchError(f"{rel}: the patch no longer produces the fixed form; "
                                 "the game source changed, update tools/recovery_patches.py")
            path.write_bytes(new.encode("utf-8"))
            result[rel] = "patched"
        elif re.search(fixed, text):
            result[rel] = "applied"
        else:
            raise PatchError(f"{rel}: neither the broken nor the fixed form was found; "
                             "the game source changed, update tools/recovery_patches.py")
    return result


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "pck_recover_full"
    try:
        for f, s in apply_patches(target).items():
            print(f"{s}: {f}")
    except PatchError as e:
        raise SystemExit(f"recovery patch failed: {e}")
