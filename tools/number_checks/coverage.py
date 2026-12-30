"""field_coverage: every numeric or boolean value the site publishes is listed in registry.json, with the
rules that compare it, the reason nothing can prove it, or what is still missing. A new figure nobody
thought about fails here."""
import gzip
import json
import re
from pathlib import Path

from number_checks.base import Rule

REGISTRY = Path(__file__).with_name("registry.json")
NAME = "field_coverage"
NUMERIC = (int, float, bool)
SLUG_FILES = ("seeds", "coop")  # per player: users/<slug>/_<name>.json.gz
MOD = "data/mod/v1"  # under the data folder: mod/v1
# A key that is a name of something (an id, an option, a game property, a date, a number) is one field
# with many keys: the site's own field names start lower case and hold no dot or hyphen.
DYNAMIC = re.compile(r"^([A-Z0-9_].*|.*[.\-].*)$")
# Objects keyed by names that do not look like one.
MAPS = frozenset("""props tally by_kind reasons never_asked ours_reasons restChoices cardsOffered relicsOffered
    eventCardsGained chars encounters""".split())


class Node:
    """One field pattern. `keys` maps a raw key to the node of the segment it stands for."""
    __slots__ = ("keys", "segments", "items", "number")

    def __init__(self):
        self.keys, self.segments, self.items, self.number = {}, {}, None, False


def _child(node, seg, key):
    child = node.keys.get(key)
    if child is None:
        name = "*" if seg in MAPS or DYNAMIC.match(key) else key
        child = node.keys[key] = node.segments.setdefault(name, Node())
    return child


def walk(value, node, seg=""):
    """Marks in the trie every place of `value` that holds a number. `seg` is the segment above."""
    kind = type(value)
    if kind is dict:
        keys = node.keys
        for key, v in value.items():
            t = type(v)
            if t is str or v is None:
                continue
            child = keys.get(key)
            if child is None:
                child = _child(node, seg, key)
            if t is dict or t is list:
                # botHealth.ours counts by reason; a help row's `ours` is a record
                walk(v, child, "ours_reasons" if key == "ours" and seg == "botHealth" else key)
            else:
                child.number = True
    elif kind is list:
        items = node.items
        if items is None:
            items = node.items = Node()
        for v in value:
            t = type(v)
            if t is dict or t is list:
                walk(v, items, seg)
            elif t in NUMERIC:
                items.number = True
    elif kind in NUMERIC:
        node.number = True


def patterns(node, path=""):
    """The dotted patterns of a trie: `timeline[].gold`, `restChoices.*`."""
    if node.number:
        yield path
    if node.items is not None:
        yield from patterns(node.items, path + "[]")
    for name, child in node.segments.items():
        yield from patterns(child, f"{path}.{name}" if path else name)


class Seen:
    """Numeric patterns found so far, with where each was first seen."""

    def __init__(self):
        self.tries, self.found, self.count = {}, {}, 0

    def add(self, kind, value, where):
        node = self.tries.get(kind)
        if node is None:
            node = self.tries[kind] = Node()
        walk(value, node, kind)
        self.count += 1
        # the trie only grows: listing it after every file would cost more than the walk
        if self.count % 200 == 0:
            self.settle(where)

    def settle(self, where):
        for kind, node in self.tries.items():
            for path in patterns(node):
                self.found.setdefault(f"{kind}:{path}", where)

    def done(self, where):
        self.settle(where)
        return self.found


def read(path):
    raw = Path(path).read_bytes()
    return json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)


def partial(player):
    """This player's published files: the runs already read, and the three kept beside them."""
    seen = Seen()
    for ts, run in player.pubs.items():
        seen.add("run", run, f"{player.slug} {ts}")
    users = player.data / "users"
    others = [("profile", users / f"{player.slug}.json.gz")]
    others += [(name, users / player.slug / f"_{name}.json.gz") for name in SLUG_FILES]
    for kind, path in others:
        if path.is_file():
            seen.add(kind, read(path), player.slug)
    return seen.done(player.slug)


def site_files(data):
    """(kind, path) of each published file that belongs to no player."""
    for path in sorted((data / "users").glob("_*.json.gz")):
        yield path.name.split(".")[0], path
    for path in sorted((data / "mod" / "v1").glob("*.json*")):
        parts = path.name.split(".")
        # pack.meta keeps its second part; a content hash does not
        yield "mod/" + ".".join(parts[:2] if parts[1] == "meta" else parts[:1]), path


def load_registry(path=REGISTRY):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def expand(pattern):
    """The patterns one registry key stands for: `timeline[].{gold,dmg}` is two."""
    group = re.search(r"\{([^{}]*)\}", pattern)
    if not group:
        return [pattern]
    return [full for choice in group[1].split(",")
            for full in expand(pattern[:group.start()] + choice + pattern[group.end():])]


def judge(found, registry, names, full):
    """(n, failures, notes) of the patterns found against the registry. `names` is every rule's name;
    `full` says the data is complete, so an entry that matched nothing is worth a note."""
    fields, figures = registry["fields"], registry["figures"]
    entries = list(fields.items()) + [(f"{f['page']} | {f['figure']}", f) for f in figures]
    bad, notes = [], []
    open_patterns = {p for key in registry["open"] for p in expand(key)}
    listed = open_patterns | {p for key in fields for p in expand(key)}
    for pattern, where in sorted(found.items()):
        if pattern not in listed:
            bad.append((pattern, f"numeric, first seen in {where}", "an entry in number_checks/registry.json"))
    for label, entry in entries:
        rules = entry.get("rules")
        if not rules and not entry.get("reason") and not entry.get("open"):
            bad.append((label, "no rules and no reason", "one of the two"))
        for name in rules or ():
            if name not in names:
                bad.append((label, f"names {name}", "a rule that exists"))
    if full:
        notes += [f"registry entry matches nothing published: {key}" for key in (*fields, *registry["open"])
                  if not any(p in found for p in expand(key))]
    unjudged = len(open_patterns & set(found))
    if unjudged:
        notes.append(f"{unjudged} published fields are not wholly compared (registry.json, open)")
    gaps = sum("open" in f for f in figures)
    if gaps:
        notes.append(f"{gaps} page figures are not wholly compared (registry.json, figures)")
    return len(found) + len(entries), bad, notes


def rule_names():
    """Every rule check_published runs. It runs as __main__, so it is asked for by the running module."""
    import sys
    for name in ("__main__", "check_published"):
        by_name = getattr(sys.modules.get(name), "BY_NAME", None)
        if by_name:
            return set(by_name)
    from number_checks.registry import all_rules
    return {r.name for r in all_rules()}


def finish(data, partials):
    seen = Seen()
    for kind, path in site_files(Path(data)):
        seen.add(kind, read(path), path.name)
    found = seen.done("the site's files")
    for slug in sorted(partials):
        for pattern, where in partials[slug].items():
            found.setdefault(pattern, where)
    full = (Path(data) / "users" / "_stats.json.gz").is_file() and len(partials) > 20
    return judge(found, load_registry(), rule_names(), full)


RULES = [
    Rule(NAME, "every published number", "number_checks/registry.json", partial=partial, finish=finish,
         needs=("tools/number_checks/*.py",
                "tools/number_checks/registry.json", "run.py", "infra/lambda/ingest/handler.py"), least=1000),
]
