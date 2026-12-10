"""
Data check: lists runs whose character is empty or missing.

    python tools/check_run_data.py                 # every local profile in local_data/users
    python tools/check_run_data.py PATH [PATH ...] # a profile file (<slug>.json.gz), a month file or a folder

run.py writes `character` as "" when a save has no usable player entry (a run record with no
`players` list, or a player without `character`). The site cannot draw such a run on a
character's page or chart, so boot.js leaves it out of the character list; this check says which
runs they are, so the cause can be looked at. It is a report, not a build blocker: nothing
calls it from the build or the deploy.

A profile file's months are read from the folder beside it (<slug>/YYYY-MM.json.gz); a profile
from before month files has its runs in the file itself. Files starting with "_" (the index,
stats, uploads) are not profiles and are skipped.

Output: one line per run, "EMPTY-CHAR <slug> <file> ts <start time> char=<value>", then
"check_run_data: N runs scanned, M without a character". Exit 1 when M > 0, 2 when a path cannot be read.

It also counts run-record enemy ids the site cannot turn into a monster name (js/run-records.js,
recordsEnemyName: a raw slot id missing from encounter_slots.json, the game's slot table). One line per
id, "UNMAPPED-ENEMY <id> <encounter> x<count>", then a total. Those only print the encounter's name
on the run page; they never change the exit code or block a build or deploy.
"""
import gzip
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _power_data():
    path = ROOT / "power_data.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _slot_table():
    path = ROOT / "encounter_slots.json"
    return json.loads(path.read_text(encoding="utf-8")).get("slots", {}) if path.exists() else {}


def enemy_is_mapped(enemy, enc, power, slots=None):
    """Mirror of recordsEnemyName in js/run-records.js: True when the record's enemy reads as a
    name: not a raw lowercase slot id, or a slot in the game's slot table (encounter_slots.json,
    tools/derive_encounter_slots.py; one that can hold several kinds of monster counts as known but
    the page names only the fight), or an id that is a monster, or the only monster of the fight, or the
    one monster of the fight whose id starts with it."""
    if not isinstance(enemy, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", enemy):
        return True
    if enemy in (slots or {}).get(str(enc), {}):
        return True
    monsters = power.get("monsters", {})
    if "MONSTER." + re.sub(r"\d+$", "", enemy).upper() in monsters:
        return True
    kinds = power.get("encounters", {}).get("ENCOUNTER." + str(enc), {}).get("monsters", [])
    if len(kinds) == 1 and kinds[0] in monsters:
        return True
    word = re.sub(r"\d+$", "", enemy).upper()
    return len([m for m in kinds if m in monsters and m.startswith("MONSTER." + word)]) == 1


def unmapped_enemies(runs, power, slots=None):
    """{(enemy, encounter): count} over the largestHit and mostOverkill records of `runs`."""
    found = {}
    for run in runs:
        records = run.get("records") if isinstance(run, dict) else None
        for key in ("largestHit", "mostOverkill"):
            hit = (records or {}).get(key)
            if isinstance(hit, dict) and not enemy_is_mapped(hit.get("enemy"), hit.get("enc"), power, slots):
                k = (hit.get("enemy"), hit.get("enc"))
                found[k] = found.get(k, 0) + 1
    return found


def default_dir():
    return Path(os.environ.get("SMS_LOCAL_USERS") or ROOT / "local_data" / "users")


def read(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def has_character(run):
    char = run.get("char") if isinstance(run, dict) else None
    return isinstance(char, str) and bool(char.strip())


def files_for(path):
    """(slug, file) pairs holding runs, for a profile file, a month file or a folder."""
    path = Path(path)
    if path.is_dir():
        found = []
        for f in sorted(path.glob("*.json.gz")):
            found += files_for(f)
        return found
    if path.name.startswith("_") or not path.name.endswith(".json.gz"):
        return []
    parent = path.parent
    if parent.name and len(path.name) == len("YYYY-MM.json.gz") and path.name[4] == "-":
        return [(parent.name, path)]   # a month file
    slug = path.name[:-len(".json.gz")]
    found = [(slug, path)]
    found += [(slug, m) for m in sorted((parent / slug).glob("????-??.json.gz"))]
    return found


def scan(paths):
    """Returns (runs scanned, [(slug, file name, ts, char value)], {(enemy, encounter): count})."""
    scanned, bad, unmapped = 0, [], {}
    power, slots = _power_data(), _slot_table()
    for slug, f in [pair for p in paths for pair in files_for(p)]:
        runs = read(f).get("runs") or []
        for k, n in unmapped_enemies(runs, power, slots).items():
            unmapped[k] = unmapped.get(k, 0) + n
        for run in runs:
            scanned += 1
            if not has_character(run):
                bad.append((slug, f.name, run.get("ts") if isinstance(run, dict) else None,
                            run.get("char", "<missing>") if isinstance(run, dict) else "<not a run>"))
    return scanned, bad, unmapped


def main(argv):
    paths = argv or [default_dir()]
    try:
        scanned, bad, unmapped = scan(paths)
    except (OSError, ValueError) as exc:
        print(f"check_run_data: cannot read: {exc}", file=sys.stderr)
        return 2
    for slug, name, ts, char in bad:
        print(f"EMPTY-CHAR {slug} {name} ts {ts} char={char!r}")
    print(f"check_run_data: {scanned} runs scanned, {len(bad)} without a character")
    for (enemy, enc), n in sorted(unmapped.items(), key=lambda kv: (-kv[1], str(kv[0]))):
        print(f"UNMAPPED-ENEMY {enemy} {enc} x{n}")
    print(f"check_run_data: {sum(unmapped.values())} run records name an enemy by an id with no monster name "
          f"({len(unmapped)} distinct); report only")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
