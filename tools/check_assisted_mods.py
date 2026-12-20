"""Fails when js/update.js's ASSISTED_MOD_IDS differs from run.py's.

    python tools/check_assisted_mods.py

The page tags a play-assisting run on its owner's profile and leaves it out of personal bests; the
server decides what stays off site-wide figures. Both read one list of mod ids, kept in two languages.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def js_ids() -> set[str]:
    text = (ROOT / "js" / "update.js").read_text(encoding="utf-8")
    m = re.search(r"const ASSISTED_MOD_IDS = \[([^\]]*)\]", text)
    if not m:
        raise SystemExit("js/update.js has no ASSISTED_MOD_IDS list")
    return set(re.findall(r'"([^"]+)"', m.group(1)))


def main() -> int:
    import run
    py, js = set(run.ASSISTED_MOD_IDS), js_ids()
    if py != js:
        print(f"ASSISTED_MOD_IDS differ: run.py {sorted(py)} vs js/update.js {sorted(js)}")
        return 1
    print(f"ASSISTED_MOD_IDS match ({', '.join(sorted(py))})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
