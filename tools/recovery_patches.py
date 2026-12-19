"""Hand fixes the decompiled game source needs before `dotnet build` works.

GDRE's decompile of the game's C# does not always compile. The v0.115.0 refresh needed three
fixes in pck_recover_full/, and a fresh recovery wipes them, so they live here and
export_game_data.py applies them before building:

  * CrashSignalHandlers.cs: the two libc P/Invokes (SigAction, SigAltStack) come out in one of
    two broken forms, and both are rewritten to a plain
    `[DllImport("libc", EntryPoint = "...", SetLastError = true)] private static extern ...;`:
      - [LibraryImport] on non-partial methods (SYSLIB1050): the attribute is swapped back;
      - the LibraryImport generator's output (CS0601, a [DllImport] (or a leftover
        [LibraryImport]) on a method with a body,
        plus [GeneratedCode]/[SkipLocalsInit] and a nested `__PInvoke` extern): the whole
        wrapper is replaced by the extern declaration, keeping EntryPoint and SetLastError.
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

# Generator-output wrapper: [DllImport( (or [LibraryImport(, as some recoveries keep it).. SetLastError ..)] + generated attributes + a method
# with a body that calls a nested __PInvoke extern. The body ends at the closing brace that
# sits at the method's own indent.
_WRAPPER = (r"^(?P<ind>[ \t]*)\[(?:DllImport|LibraryImport)\((?P<args>[^\]\r\n]*SetLastError = true)\)\](?P<nl>\r?\n)"
            r"(?:[ \t]*\[(?:GeneratedCode|SkipLocalsInit)[^\r\n]*\]\r?\n)+"
            r"[ \t]*(?:(?:private|public|internal|unsafe|static)\s+)+(?P<ret>[\w<>*\[\]?.]+)\s+"
            r"(?P<name>\w+)\((?P<params>[^)]*)\)\s*\{(?s:.*?)^(?P=ind)\}")


def _fix_crash(m):
    if m.group(0) == "[LibraryImport(":
        return "[DllImport("
    ind, nl = m.group("ind"), m.group("nl")
    params = " ".join(m.group("params").split())
    return (f'{ind}[DllImport({m.group("args")})]{nl}'
            f'{ind}private static extern unsafe {m.group("ret")} {m.group("name")}({params});')


# (file, broken-form regex, replacement, fixed-form regex). Applied to the whole file text.
# A replacement of None means ModStorage's own fixer; a callable gets the match.
PATCHES = [
    ("src/Core/Debug/CrashSignalHandlers.cs",
     r"(?m)" + _WRAPPER + r"|\[LibraryImport\(", _fix_crash,
     # a libc DllImport whose method is `extern` (the wrapper's inner __PInvoke has no
     # SetLastError, and its outer method has a body, so neither counts)
     r"\[DllImport\(\"libc\", EntryPoint = \"[^\"]*\", SetLastError = true\)\][^;{]*\bextern\b"),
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
