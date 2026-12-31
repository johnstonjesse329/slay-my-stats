"""Record which repo files each test file opens, so a later change can skip the tests it cannot reach.

run_tests.py puts this folder on every child's PYTHONPATH, so the pytest process and each Python it starts record. It
only writes a record: nothing decides on it yet. A process that cannot record (not Python, Python run with -I, -S or
-E, an environment without these variables, git working on this repo, or one that never finished) marks the record
"spawned", meaning incomplete. Existence checks (exists, stat) raise no event, so whatever uses these records must
treat an added, removed or renamed file as affecting every test.

    python tools/reads_plugin/reads_hook.py      # how much has been recorded so far

Only it and sitecustomize.py sit in this folder, because the folder goes on PYTHONPATH.
"""
from __future__ import annotations

import atexit
import json
import os
import shlex
import sys
import uuid
from pathlib import Path

ROOT_VAR, OUT_VAR = "SMST_READS_ROOT", "SMST_READS_OUT"
STORE = "test-reads.json"   # in the git common dir, shared by every worktree


def child_env(root: Path, out: Path, pythonpath: str) -> dict:
    here = str(Path(__file__).resolve().parent)
    return {ROOT_VAR: str(Path(root).resolve()), OUT_VAR: str(out),
            "PYTHONPATH": here + (os.pathsep + pythonpath if pythonpath else "")}


def unseen(executable, argv, cwd, env, root: str, out: str) -> bool:
    """True when a started process may read this repo without recording it."""
    if isinstance(argv, (list, tuple)):
        argv = [os.fsdecode(a) for a in argv]
    else:   # Windows hands the audit hook one command line
        argv = [a.strip('"') for a in shlex.split(os.fsdecode(argv), posix=False)]
    name = os.path.basename(os.fsdecode(executable or (argv[0] if argv else ""))).lower().removesuffix(".exe")
    if name.startswith("python"):
        options = []
        for a in argv[1:]:
            if not a.startswith("-") or a in ("-c", "-m"):
                break
            options.append(a)
        env = os.environ if env is None else env
        same = all(os.path.normcase(os.path.abspath(env.get(var) or os.devnull)) + os.sep ==
                   os.path.normcase(os.path.abspath(want)) + os.sep for var, want in ((ROOT_VAR, root), (OUT_VAR, out)))
        return any(set(o[1:]) & set("ISE") for o in options) or not same \
            or str(Path(__file__).resolve().parent) not in env.get("PYTHONPATH", "")
    if name == "git":
        low = os.path.normcase(root)
        return any((os.path.normcase(os.path.abspath(p)) + os.sep).startswith(low)
                   for p in (os.fsdecode(cwd or os.getcwd()), *(a for a in argv[1:] if os.path.isabs(a))))
    return True


def _start() -> None:
    root, out = os.environ.get(ROOT_VAR), os.environ.get(OUT_VAR)
    if not (root and out):
        return
    prefix = os.path.normcase(os.path.abspath(root)) + os.sep
    files, folders, spawned = set(), set(), [False]

    def inside(path) -> str | None:
        if not isinstance(path, (str, bytes, os.PathLike)):
            return None
        full = os.path.abspath(os.fsdecode(path))
        if os.path.normcase(full + os.sep) == prefix:
            return "."
        return full[len(prefix):].replace("\\", "/") if os.path.normcase(full).startswith(prefix) else None

    def note(event, args):
        if event == "open":
            mode = args[1]
            written = isinstance(mode, str) and set(mode) & set("wax") or isinstance(mode, str) and "+" in mode and "r" not in mode
            if not written and (got := inside(args[0])):
                files.add(got)
        elif event in ("shutil.copyfile", "shutil.copy2", "sqlite3.connect", "_winapi.CopyFile2"):
            if got := inside(args[0]):
                files.add(got)
        elif event == "exec":   # a module served from the .pyc cache, loaded by path, opens no source
            if got := inside(getattr(args[0], "co_filename", None)):
                files.add(got)
        elif event in ("os.listdir", "os.scandir"):
            if got := inside(args[0] if args[0] is not None else "."):
                folders.add(got)
        elif event == "subprocess.Popen":
            if unseen(*args[:4], root=root, out=out):
                spawned[0] = True
        elif event in ("os.system", "os.spawn", "os.startfile"):
            spawned[0] = True

    def hook(event, args):
        try:
            note(event, args)
        except Exception:  # noqa: BLE001 - recording must never fail a test; an unknown read spoils the record
            spawned[0] = True

    def write() -> None:
        for module in list(sys.modules.values()):   # an import served from the .pyc cache opens no source
            if got := inside(getattr(module, "__file__", None)):
                files.add(got)
        native = "duckdb" in sys.modules   # it opens files without telling Python
        doc = {"files": sorted(files), "folders": sorted(folders), "spawned": spawned[0] or native}
        Path(out, f"reads-{ident}.json").write_text(json.dumps(doc), encoding="utf-8")

    ident = uuid.uuid4().hex
    Path(out, f"reads-{ident}.started").touch()   # a process killed before it writes leaves this alone
    sys.addaudithook(hook)
    atexit.register(write)


def collected(out: Path) -> dict | None:
    """The union of what the processes of one test file wrote into `out`, or None when none did."""
    docs = [json.loads(p.read_text(encoding="utf-8")) for p in Path(out).glob("reads-*.json")]
    if not docs:
        return None
    unfinished = len(list(Path(out).glob("reads-*.started"))) > len(docs)
    return {"files": sorted({f for d in docs for f in d["files"]}),
            "folders": sorted({f for d in docs for f in d["folders"]}),
            "spawned": unfinished or any(d["spawned"] for d in docs)}


def load(store: Path) -> dict:
    try:
        return json.loads(Path(store).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(store: Path, commit: str, records: dict, green: set) -> None:
    """Merge the records of the test files that passed; one that did not may have stopped before its reads."""
    have = load(store)
    have.update({test: {**rec, "commit": commit} for test, rec in records.items() if test in green and rec})
    tmp = Path(f"{store}.{os.getpid()}")
    tmp.write_text(json.dumps(have), encoding="utf-8")
    os.replace(tmp, store)


if __name__ == "__main__":
    import subprocess
    common = subprocess.check_output(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], text=True).strip()
    records = load(Path(common, STORE))
    alone = sum(not r["spawned"] for r in records.values())
    print(f"{len(records)} test files recorded; {alone} have a complete record.")
else:
    _start()
