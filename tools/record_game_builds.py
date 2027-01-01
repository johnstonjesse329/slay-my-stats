"""Record game_builds snapshots as verified, so the game_values rule fails when one changes.

    python tools/record_game_builds.py v0.115.0 [...]    after checking those snapshots' values

Refuses while game_values finds a value that differs from the game source."""
import json
import sys

from number_checks import game_data as gd


def main(argv):
    paths = [gd.ROOT / "game_builds" / f"{v}.json" for v in argv]
    if not paths or not all(p.is_file() for p in paths):
        print("name snapshots that are in game_builds/, as in v0.115.0")
        return 2
    tally = gd.Tally()
    gd._against_source(tally)
    if tally.bad:
        print(f"not recorded: {len(tally.bad)} values differ from the game source, first {tally.bad[0]}")
        return 1
    record = gd.ROOT / gd.VERIFIED
    verified = json.loads(record.read_text(encoding="utf-8")) if record.is_file() else {}
    verified.update({p.stem: gd.snapshot_hash(p) for p in paths})
    record.write_text(json.dumps(verified, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"recorded {', '.join(argv)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
