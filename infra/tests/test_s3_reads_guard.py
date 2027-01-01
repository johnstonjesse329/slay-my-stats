"""Guard: every place under tools/ that can read S3 objects in bulk is listed here with its reason.

Unwatched bulk reads (release backups, rebuilds, an analysis script re-reading every upload) are
what the bucket's bill is made of. The syntax tree of each tool is searched for get_object,
download_*, S3Store, a boto3 S3 resource, `aws s3 sync/cp`, list_objects* and a store's .list,
.list_modified or .list_sizes (on any object, since a helper can be handed a store under any name), by name, so an alias or a method
held in a variable is found too. A new one fails until it goes through tools/blob_cache.py or
tools/s3_cache.py, or is added to ALLOWED with why it is not a bulk read.

Not seen: a method name built at run time, non-Python files, code outside tools/, another read
added inside a function already listed, a store's list method held in a variable, and callers of a listed helper that returns a store.
"""
import ast
import re
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent.parent / "tools"

_CLI = re.compile(r"\bs3 (?:sync|cp)\b|\bs3api get-object\b")


def _text(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _found(node):
    """The kinds of S3 read one node is."""
    name = (node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name)
            else _text(node))
    if isinstance(node, ast.ImportFrom):
        names = {a.name for a in node.names}
        if "S3Store" in names:
            yield "S3Store"
        if "resource" in names and node.module == "boto3":
            yield "resource"
    if name and name.startswith("list_objects"):
        yield "list_objects"
    # calls only: `args.list` is a flag, not a store
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("list", "list_modified", "list_sizes")):
        yield "list"
    if name == "get_object":
        yield "get_object"
    if name and re.fullmatch(r"download_(file|fileobj)", name):
        yield "download"
    if name == "S3Store" and not isinstance(node, ast.Constant):
        yield "S3Store"
    if isinstance(node, ast.Attribute) and node.attr == "resource" and ast.unparse(node.value) == "boto3":
        yield "resource"
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "resource":
        first = [*node.args[:1], *(k.value for k in node.keywords if k.arg == "service_name")]
        if any(_text(a) == "s3" for a in first) and ast.unparse(node.func.value) != "boto3":
            yield "resource"
    if isinstance(node, (ast.List, ast.Tuple)):
        words = [_text(e) for e in node.elts]
        if any(a == "s3" and b in ("sync", "cp") or a == "s3api" and b == "get-object"
               for a, b in zip(words, words[1:])):
            yield "aws s3"
    if _text(node) and _CLI.search(node.value):
        yield "aws s3"


def scan(source):
    """{(top-level function or class, kind)} of one source file. Docstrings are not reads."""
    found = set()

    def walk(node, where):
        if isinstance(node, ast.Expr) and _text(node.value) is not None:
            return
        found.update((where, kind) for kind in _found(node))
        for child in ast.iter_child_nodes(node):
            inside = where
            if where == "<module>" and isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                inside = child.name
            walk(child, inside)

    walk(ast.parse(source), "<module>")
    return found


def reads(folder):
    return {(path.relative_to(folder).as_posix(), where, kind)
            for path in sorted(folder.rglob("*.py")) if not path.name.startswith("test_")
            for where, kind in scan(path.read_text(encoding="utf-8-sig"))}


# (file under tools/, top-level function or class, kind): why it may stay. BULK marks a known
# bulk reader that does not use a cache yet.
ALLOWED = {
    ("apply_agent_readonly.py", "check", "get_object"):
        "one object per bucket, a permission check",
    ("compare_runs.py", "Overlay", "list"):
        "passes listings on; compare_runs reads a folder copy, not a bucket",
    ("patch_runs.py", "_Only", "list"):
        "narrows the listing of one player's uploads; reads nothing",
    ("patch_runs.py", "_times", "list"):
        "upload times only",
    ("patch_runs.py", "_uploaded", "list"):
        "names only: who uploaded after the plan",
    ("patch_runs.py", "main", "S3Store"):
        "bulk, read through tools/blob_cache.py",
    ("patch_runs.py", "object_hashes", "list_objects"):
        "names and ETags only",
    ("patch_runs.py", "uploads", "list"):
        "bulk, its store is read through tools/blob_cache.py",
    ("blob_cache.py", "_Reads", "get_object"):
        "the cache itself",
    ("build_mod_pack.py", "publish_gamma", "S3Store"):
        "reads three summary objects",
    ("daily_data_check.py", "Counted", "get_object"):
        "counting wrapper under tools/s3_cache.py, which fetches only changed objects",
    ("daily_data_check.py", "Watched", "get_object"):
        "the same wrapper",
    ("data_backup.py", "_fetch", "get_object"):
        "snapshots; only objects whose cached copy no longer matches the listing",
    ("deploy.py", "_RegistryStore", "get_object"):
        "the build registry, single objects",
    ("deploy.py", "mark_rollback", "get_object"):
        "one marker object",
    ("deploy.py", "read_art_manifest", "get_object"):
        "one manifest object",
    ("deploy.py", "read_rebuild_marker", "get_object"):
        "one marker object",
    ("deploy.py", "reheader", "aws s3"):
        "copies within the site bucket on S3's side, nothing downloaded",
    ("deploy.py", "upload_changed_dist", "aws s3"):
        "uploads only",
    ("feedback_migrate.py", "s3_notes", "get_object"):
        "one-off migration of the gamma feedback notes",
    ("find_unknown_ids.py", "main", "S3Store"):
        "BULK, uncached: hand-run one-off scan of every raw upload",
    ("measured_diff.py", "_store", "S3Store"):
        "BULK, uncached: hand-run comparison of two buckets",
    ("rebuild_profiles.py", "_s3_store", "S3Store"):
        "bulk, read through tools/blob_cache.py",
    ("rebuild_stats.py", "main", "S3Store"):
        "bulk, read through tools/blob_cache.py",
    ("refresh_fight_demand.py", "refresh", "get_object"):
        "one object",
    ("remove_profile.py", "main", "S3Store"):
        "hand-run removal of named players",
    ("remove_runs.py", "main", "S3Store"):
        "hand-run removal from one player",
    ("s3_cache.py", "ObjectCache", "get_object"):
        "the other cache",
    ("seed_gamma.py", "main", "S3Store"):
        "the profile index only",
    ("seed_gamma.py", "main", "aws s3"):
        "bucket-to-bucket copy on S3's side, nothing downloaded",
    ("ship.py", "read_rebuild_marker", "aws s3"):
        "one marker object",
    ("smoke_site.py", "read_upload_note", "get_object"):
        "one upload note",
    ("upload_check.py", "open_store", "S3Store"):
        "one gamma test player",
    ("validate_parser.py", "from_bucket", "S3Store"):
        "BULK, uncached: hand-run parser check over every raw upload",
    ("apply_agent_readonly.py", "check", "list_objects"):
        "one key per bucket, a permission check",
    ("blob_cache.py", "_Reads", "list_objects"):
        "the cache's own listing",
    ("build_showcase.py", "_ToLocal", "list"):
        "passes the listing on to the refresh; lists names, reads nothing",
    ("daily_data_check.py", "etags", "list_objects"):
        "names and ETags only",
    ("data_backup.py", "_listing", "list_objects"):
        "names only; decides what the cache already holds",
    ("deploy.py", "read_art_manifest", "list_objects"):
        "names and ETags only, to seed the art manifest",
    ("feedback_migrate.py", "s3_notes", "list_objects"):
        "one-off migration of the gamma feedback notes",
    ("find_unknown_ids.py", "main", "list"):
        "BULK, uncached: hand-run one-off scan of every raw upload",
    ("measured_diff.py", "_keys", "list"):
        "BULK, uncached: hand-run comparison of two buckets",
    ("rebuild_profiles.py", "_players", "list"):
        "bulk, its store is read through tools/blob_cache.py",
    ("rebuild_profiles.py", "main", "list"):
        "names only, from the cached store",
    ("rebuild_profiles.py", "rederive_measured", "list"):
        "names only, from the cached store",
    ("rebuild_scope.py", "raw_matches", "list"):
        "bulk, reads the store its caller passes: the rebuild's cached one",
    ("s3_burst_report.py", "list_files", "list_objects"):
        "lists the access logs; the report samples what it reads",
    ("s3_cache.py", "CachedStore", "list"):
        "the other cache",
    ("s3_cache.py", "ObjectCache", "list_objects"):
        "the other cache's listing",
    ("shared_dir_store.py", "SharedDirStore", "list"):
        "passes listings on; reads nothing",
    ("upload_check.py", "cleanup_plan", "list"):
        "one gamma test player",
    ("upload_check.py", "upload_ids", "list"):
        "one gamma test player",
    ("validate_parser.py", "from_bucket", "list"):
        "BULK, uncached: hand-run parser check over every raw upload",
}


class S3ReadsGuard(unittest.TestCase):
    def test_every_s3_read_is_listed(self):
        self.assertEqual(sorted(reads(TOOLS) - set(ALLOWED)), [],
                         "New S3 reads under tools/. Read in bulk through tools/blob_cache.py or "
                         "tools/s3_cache.py, or add the entry to ALLOWED with why it is not a bulk read.")

    def test_no_stale_entry(self):
        self.assertEqual(sorted(set(ALLOWED) - reads(TOOLS)), [], "remove these from ALLOWED")

    def test_planted_reads_are_seen(self):
        for source, kind in (
                ("def f(c):\n    read = c.get_object\n    return [read(Key=k) for k in K]\n", "get_object"),
                ("def f(c):\n    return getattr(c, 'get_object')(Key=1)\n", "get_object"),
                ("from handler import S3Store as Store\ndef f():\n    return Store('b')\n", "S3Store"),
                ("def f(h):\n    make = h.S3Store\n    return make('b')\n", "S3Store"),
                ("def f(c):\n    get = c.download_fileobj\n", "download"),
                ("def f(store):\n    return [store.get(k) for k in store.list('raw/')]\n", "list"),
                ("def f(s):\n    return s.list_modified('users/')\n", "list"),
                ("def f(c):\n    for p in c.get_paginator('list_objects_v2').paginate():\n        pass\n",
                 "list_objects"),
                ("import boto3 as b\ndef f():\n    return b.resource('s3')\n", "resource"),
                ("from boto3 import resource as r\n", "resource"),
                ("def f():\n    run(['aws', 's3', 'sync', a, b])\n", "aws s3"),
                ("def f():\n    os.system(f'aws s3 cp {a} .')\n", "aws s3")):
            self.assertIn(kind, {k for _, k in scan(source)}, source)

    def test_docstrings_are_not_reads(self):
        self.assertEqual(scan('"""aws s3 sync s3://b/raw/ x"""\ndef f():\n    """S3Store"""\n'), set())


if __name__ == "__main__":
    unittest.main()
