"""card_versions.json: the game build each card was last changed in, from the patch notes.

The Cards page counts a card's runs only since this build ("count only runs since its last
rework"), so a card that was reworked is not judged by runs of its old form. Same rule as the
run DB's `card_last_change` view (tools/run_db.py): the newest patch-note line that names the
card in bold and is not a "Fixed" line. Builds in tools/game_builds_policy.json's beta list
are skipped, since their runs stay out of the aggregates; the Major Update that follows a
beta lists its changes again.

    python tools/build_card_versions.py [--notes steam_news.json] [--cards card_data.json]

Output (committed, read by build_site.py): {"CARD.ID": "v0.113.0", ...}; a card the notes never
name is absent, and counts every build. Rerun after fetching patch notes (run_db.py --fetch-notes).
"""
import argparse
import collections
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))


def card_versions(news, card_names, beta=()):
    """{card id: build} from Steam news items; `card_names` maps card id -> display name."""
    import run_db
    counts = collections.Counter(n.lower() for n in card_names.values() if n)
    ids = {n.lower(): c for c, n in card_names.items() if n and counts[n.lower()] == 1}
    _, changes = run_db.note_rows(news, ids)
    last = {}
    for build, key, _day, _channel, verb, _kind, _name, card, _text in changes:
        if not card or verb == "Fixed" or build in beta or key is None:
            continue
        if card not in last or key > last[card][0]:
            last[card] = (key, build)
    return {card: build for card, (key, build) in sorted(last.items())}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--notes", default=str(ROOT / "local_data" / "patch_notes" / "steam_news.json"))
    ap.add_argument("--cards", default=str(ROOT / "card_data.json"))
    ap.add_argument("--out", default=str(ROOT / "card_versions.json"))
    args = ap.parse_args()
    news = json.loads(Path(args.notes).read_text(encoding="utf-8"))["appnews"]["newsitems"]
    cards = json.loads(Path(args.cards).read_text(encoding="utf-8"))
    names = {cid: c.get("name") or c.get("title") for cid, c in cards.items()}
    import game_builds
    out = card_versions(news, names, game_builds.load_policy()["beta"])
    Path(args.out).write_text(json.dumps(out, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"{len(out)} cards with a recorded change -> {args.out}")


if __name__ == "__main__":
    main()
