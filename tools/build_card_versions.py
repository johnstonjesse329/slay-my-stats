"""card_versions.json: the game build each card (and relic) was last changed in.

The Cards page counts a card's runs only since this build ("count only runs since its last
rework"), so a card that was reworked is not judged by runs of its old form. Two sources, because
the patch notes are incomplete and the snapshots are the ground truth:

  diff    what actually differs between consecutive STABLE game-data snapshots (game_builds/*.json):
          the ID's meaning (tools/game_builds.py CARD_MEANING / RELIC_MEANING, text included) or its
          analysis payload (tools/game_data_resolver.py; normalised by gdr.normalise, the same form the
          payload hash uses, so 4 vs 4.0 or whitespace is no change). The change is dated at the first
          snapshot that shows it.
  notes   Steam patch-note lines (the run DB's rule: a bold card name on a line that is not "Fixed")
          for builds WITHOUT a snapshot, which a diff cannot see. When such a build falls inside the
          window a diff change spans (between the snapshot that last held the ID and the one that
          shows the change), the notes pin the change to that build and the source is "both".

Beta builds (tools/game_builds_policy.json) never reach the stable last change: their diffs (against
the stable snapshots before them) and note lines go in a separate "beta" section.

    python tools/build_card_versions.py [--notes FILE] [--refresh-notes [steam_news.json]]

Inputs are tracked only (the staleness guard must answer the same in every checkout): game_builds/ and
tools/patch_notes_card_changes.json, the bold-named lines of the version-titled Steam news items, with
their title, date and url. --refresh-notes rewrites that file from local_data/patch_notes/steam_news.json
(or the file given) after fetching notes (run_db.py --fetch-notes); card names come from the newest stable snapshot.

Outputs (committed):
  card_versions.json          {"CARD.ID": "v0.113.0", ...} the stable last change, read by build_site.py
                              and the Lambda; an ID never changed is absent and counts every build.
  card_versions_changes.json  {"stable": {id: [{"build", "source"}]}, "beta": {id: [{"build", "source"}]}}
                              every recorded change with its source: diff | notes | both.
The guard (tools/game_builds.py --check) fails when these files are not what this tool would write
now (stale). Rerun after a new snapshot or after fetching patch notes (run_db.py --fetch-notes).
"""
import argparse
import collections
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import game_builds as gb  # noqa: E402

CHANGES_FILE = "card_versions_changes.json"
DEFAULT_NOTES = HERE / "patch_notes_card_changes.json"      # tracked: the guard reads only this
LOCAL_NEWS = ROOT / "local_data" / "patch_notes" / "steam_news.json"   # ignored: only --refresh-notes reads it


def note_changes(news, card_names):
    """[(build, build key, card id)] for the non-Fixed patch-note lines naming a card."""
    import run_db
    counts = collections.Counter(n.lower() for n in card_names.values() if n)
    ids = {n.lower(): c for c, n in card_names.items() if n and counts[n.lower()] == 1}
    _, changes = run_db.note_rows(news, ids)
    return [(b, key, card) for b, key, _d, _ch, verb, _k, _n, card, _t in changes
            if card and verb != "Fixed" and key is not None]


def card_versions(news, card_names, beta=()):
    """{card id: build} from Steam news items alone (the notes half; `card_names` maps card id -> name)."""
    last = {}
    for build, key, card in note_changes(news, card_names):
        if build not in beta and (card not in last or key > last[card][0]):
            last[card] = (key, build)
    return {card: build for card, (key, build) in sorted(last.items())}


def diff_changes(root, builds, baseline=(), *, policy):
    """[(id, build, window_lo)] for every ID whose meaning or analysis payload differs from the last snapshot
    (of `baseline` then `builds`, in version order) that held it. `window_lo` is that earlier build."""
    import game_data_resolver as gdr
    res = gdr.Resolver(Path(root), policy)
    last, out = {}, []
    for build in [*baseline, *builds]:
        meanings = gb.snapshot_meanings(build, root)
        now = {}
        for i, m in meanings.items():
            kind = "card" if i.startswith("CARD.") else "relic"
            now[i] = (m, gdr.normalise(res.payload(build, kind, i)))
        for i, state in now.items():
            if i in last and last[i][1] != state and build in builds:
                out.append((i, build, last[i][0]))
            last[i] = (build, state)
    return out


def compute(root, news=None, card_names=None, *, policy):
    """{"stable": {id: [{"build", "source"}]}, "beta": {...}} from the snapshots under `root` and, when
    given, patch-note items `news`."""
    root = Path(root)
    beta = set(policy["beta"])
    snaps = sorted(gb.snapshots(root), key=lambda b: gb.build_key(b) or 0)
    stable_snaps = [b for b in snaps if b not in beta]
    notes = [n for n in (note_changes(news, card_names or {}) if news else []) if n[0] not in snaps]
    out = {"stable": {}, "beta": {}}

    def add(section, i, build, source):
        rows = out[section].setdefault(i, [])
        if not any(r["build"] == build for r in rows):
            rows.append({"build": build, "source": source})

    used = set()
    for i, build, lo in diff_changes(root, stable_snaps, policy=policy):
        pinned = sorted({(k, b) for b, k, c in notes
                         if c == i and b not in beta and (gb.build_key(lo) or 0) < k < (gb.build_key(build) or 0)})
        if pinned:
            used.add((i, pinned[-1][1]))
            add("stable", i, pinned[-1][1], "both")
        else:
            add("stable", i, build, "diff")
    for b, k, c in notes:
        if b not in beta and (c, b) not in used:
            add("stable", c, b, "notes")
    for b in snaps:
        if b in beta:
            earlier = [s for s in stable_snaps if (gb.build_key(s) or 0) < (gb.build_key(b) or 0)]
            for i, build, _lo in diff_changes(root, [b], baseline=earlier, policy=policy):
                add("beta", i, build, "diff")
    for b, k, c in notes:
        if b in beta:
            add("beta", c, b, "notes")
    for section in out.values():
        for rows in section.values():
            rows.sort(key=lambda r: gb.build_key(r["build"]) or 0)
    return {s: dict(sorted(v.items())) for s, v in out.items()}


def flat(changes):
    """{id: newest stable change build}: the card_versions.json content."""
    return {i: max((r["build"] for r in rows), key=lambda b: gb.build_key(b) or 0)
            for i, rows in sorted(changes["stable"].items())}


def load_news(path):
    """Steam news items from the tracked notes file (or a raw steam_news.json), None when absent."""
    p = Path(path)
    if not p.is_file():
        return None
    data = json.loads(p.read_text(encoding="utf-8"))
    return data["items"] if "items" in data else data["appnews"]["newsitems"]


def extract_notes(news):
    """The minimal tracked form: per version-titled item its title, date, url and bold-named list lines."""
    import re
    out = []
    for it in sorted(news, key=lambda i: i.get("date") or 0):
        if not re.search(r"v\d+\.\d+\.\d+", it.get("title") or ""):
            continue
        lines = [ln for ln in (it.get("contents") or "").split("\n") if "[*]" in ln and "[b]" in ln]
        out.append({"title": it["title"], "date": it["date"], "url": it.get("url"), "contents": "\n".join(lines)})
    return out


def refresh_notes(src=LOCAL_NEWS, dest=DEFAULT_NOTES):
    news = load_news(src)
    if news is None:
        raise SystemExit(f"no patch notes at {src} (python tools/run_db.py --fetch-notes)")
    items = extract_notes(news)
    Path(dest).write_text(json.dumps({"items": items}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return len(items)


def card_names(root, policy):
    """{card id: name} from the newest stable game_builds snapshot (tracked), not the ignored card_data.json."""
    root = Path(root)
    beta = set(policy["beta"])
    stable = sorted((b for b in gb.snapshots(root) if b not in beta), key=lambda b: gb.build_key(b) or 0)
    if not stable:
        return {}
    cards = json.loads((root / gb.BUILDS_DIR / f"{stable[-1]}.json").read_text(encoding="utf-8")).get("catalog", {}).get("cardData", {})
    return {cid: c.get("name") or c.get("title") for cid, c in cards.items()}


def stale_problems(root, news=None, *, tracked, policy):
    """Guard lines: card_versions.json / card_versions_changes.json differ from what compute() writes now.
    Without `news` only the snapshot-diff part is compared (every diff-derived change must be recorded and
    reach the flat file); with it the files must match exactly.
    `root` holds the ignored snapshots; `tracked` the tracked card_versions*.json (and policy is the
    caller's parsed tools/game_builds_policy.json): two roots, never one for both."""
    root, tracked = Path(root), Path(tracked)
    want = compute(root, news, card_names(root, policy), policy=policy)
    fp, cp = tracked / "card_versions.json", tracked / CHANGES_FILE
    have_flat = json.loads(fp.read_text(encoding="utf-8")) if fp.is_file() else {}
    have = json.loads(cp.read_text(encoding="utf-8")) if cp.is_file() else {"stable": {}, "beta": {}}
    out = []
    if news is not None:
        if have_flat != flat(want) or have != want:
            out.append("card_versions.json / card_versions_changes.json are stale: run python "
                       "tools/build_card_versions.py")
        return out
    beta = set(policy["beta"])
    snaps = sorted(gb.snapshots(root), key=lambda x: gb.build_key(x) or 0)
    stable = [x for x in snaps if x not in beta]
    key = lambda x: gb.build_key(x) or 0   # noqa: E731
    wanted = [("stable", i, build, lo) for i, build, lo in diff_changes(root, stable, policy=policy)]
    for x in snaps:
        if x in beta:
            earlier = [s for s in stable if key(s) < key(x)]
            wanted += [("beta", i, build, lo) for i, build, lo in diff_changes(root, [x], baseline=earlier, policy=policy)]
    for section, i, build, lo in wanted:
        # a diff change is recorded at its snapshot, or at a notes-pinned build inside its window
        rows = [r for r in have.get(section, {}).get(i, []) if key(lo) < key(r["build"]) <= key(build)]
        if not rows:
            out.append(f"card_versions_changes.json lacks the {section} change of {i} in {build} "
                       f"(source diff): run python tools/build_card_versions.py")
        elif section == "stable" and key(have_flat.get(i)) < key(max((r["build"] for r in rows), key=key)):
            out.append(f"card_versions.json has {i} at {have_flat.get(i)}, older than its change in "
                       f"{build}: run python tools/build_card_versions.py")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--notes", default=str(DEFAULT_NOTES))
    ap.add_argument("--refresh-notes", nargs="?", const=str(LOCAL_NEWS), metavar="STEAM_NEWS_JSON",
                    help="rewrite the tracked notes file from local_data/patch_notes (or the file given), then rebuild")
    ap.add_argument("--out", default=str(ROOT / "card_versions.json"))
    args = ap.parse_args()
    if args.refresh_notes:
        print(f"{refresh_notes(args.refresh_notes)} version-titled news items -> {DEFAULT_NOTES}")
    news = load_news(args.notes)
    if news is None:
        raise SystemExit(f"no patch notes at {args.notes} (python tools/build_card_versions.py --refresh-notes)")
    policy = gb.load_policy(ROOT / "tools" / "game_builds_policy.json")
    names = card_names(ROOT, policy)
    changes = compute(ROOT, news, names, policy=policy)
    out = flat(changes)
    Path(args.out).write_text(json.dumps(out, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    Path(args.out).with_name(CHANGES_FILE).write_text(json.dumps(changes, indent=1, sort_keys=True) + "\n",
                                                      encoding="utf-8")
    src = collections.Counter(rows[-1]["source"] for rows in changes["stable"].values())
    print(f"{len(out)} IDs with a recorded change -> {args.out} ({dict(src)}); "
          f"{len(changes['beta'])} IDs changed only in beta")


if __name__ == "__main__":
    main()
