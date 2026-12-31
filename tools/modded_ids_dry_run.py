"""
tools/modded_ids_dry_run.py — What the off-game content check holds among published runs. Offline, read-only.

Reads a copy of the site's data folder (users/, raw/, ids/): the players in users/_index.json.gz and
the months their summaries list. Each stored run is judged by its latest raw copy, as a rebuild
would. Writes report.txt, report.json and patch-list.json (the published runs to take down, with who
else has the same game) into --out (players' data: keep it out of the repo), and prints totals only.

    python tools/modded_ids_dry_run.py <site folder> --out <folder>
"""
import argparse
import collections
import gzip
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "infra" / "lambda" / "ingest"), str(ROOT / "tools")]

import build_known_ids  # noqa: E402
import build_run_ids  # noqa: E402
import cpu_affinity  # noqa: E402
import handler  # noqa: E402
import modded  # noqa: E402
import run  # noqa: E402


def load(path: Path):
    body = path.read_bytes()
    return json.loads(gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body)


def raw_runs(folder: Path, stored: set, known: frozenset, extra: frozenset) -> dict:
    """{start_time: what the raw copies say} for one account, the latest copy deciding."""
    out = {}
    for path in sorted(folder.glob("*.gz")):
        try:
            lines = list(handler.iter_upload_lines(path.read_bytes()))
        except handler.IngestError:
            continue
        for line in lines:
            try:
                d = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(d, dict) or d.get("start_time") not in stored:
                continue
            got = out.setdefault(d["start_time"], {"listed": False, "mods": set()})
            report = d.get("slay_my_stats_mod")
            mods = report.get("mods") if isinstance(report, dict) else None
            if isinstance(mods, list):
                got["listed"] = True
                got["mods"] |= {str(m.get("id")) for m in mods
                                if isinstance(m, dict) and m.get("affects_gameplay") is True}
            d.pop("telemetry", None)
            got["outcome"], got["ids"] = modded.classify(d, known, extra)
            got["old"] = handler.unknown_ids(d, known)
            if got["outcome"] != modded.UNKNOWN and not got["old"]:
                got["clean"] = True  # this copy would publish it again at a rebuild
    return out


def totals(runs_by_player: dict) -> dict:
    out = handler.empty_stats()
    for slug, runs in runs_by_player.items():
        handler.merge_stats(out, handler.tally(runs, slug))
    return out


def headline(stats: dict) -> dict:
    return {"allRuns": stats["allRuns"], **{f"{m} {k}": round(stats[m][k]) for m in ("solo", "multi")
                                            for k in ("runs", "wins", "minutes")}}


def figures(value, path=()):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from figures(v, (*path, k))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from figures(v, (*path, i))
    elif isinstance(value, (int, float)):
        yield path, value


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("site", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    cpu_affinity.avoid_cpu0()
    known = frozenset(build_known_ids.load(with_builds=True))
    extra = frozenset(build_run_ids.load())
    listed = [p["slug"] for p in load(args.site / "users" / "_index.json.gz")["players"]]
    accounts = collections.defaultdict(list)
    for path in (args.site / "ids").glob("*.json.gz"):
        accounts[load(path)["slug"]].append(path.name.split(".")[0])

    before, after, changes = {}, {}, []
    games = collections.defaultdict(set)  # (seed, party, ascension, result, floor) -> slugs with a copy
    patch = []
    by_id = collections.defaultdict(list)   # id -> [(slug, ts, build, raw facts)]
    seen = collections.Counter()
    for slug in listed:
        summary = load(args.site / "users" / f"{slug}.json.gz")
        runs = [r for m in sorted(summary.get("months", {}))
                for r in load(args.site / "users" / slug / f"{m}.json.gz")["runs"]]
        stamps = {r["ts"] for r in runs}
        raw = {}
        for account in accounts.get(slug, ()):
            raw.update(raw_runs(args.site / "raw" / account, stamps, known, extra))
        marked = []  # the runs left once the caught ones are taken down
        for r in runs:
            seen["stored"] += 1
            got = raw.get(r["ts"])
            game = None
            if r.get("mp") and r.get("seed"):
                game = (r["seed"], tuple(r.get("party") or ()), r.get("asc"), bool(r.get("won")), r.get("floor"))
                games[game].add(slug)
            if got is None:
                seen["no raw copy"] += 1
                marked.append(r)
                continue
            if got["outcome"] == modded.NO_COVERAGE:
                seen["no coverage"] += 1
            if got["old"]:
                seen["held by the existing check, yet published"] += 1
            if got["outcome"] != modded.UNKNOWN:
                marked.append(r)
                continue
            counted = not run.run_is_assisted(r) and r.get("floor") not in (0, 1, 2)
            seen["caught"] += 1
            seen["caught and counted"] += counted
            seen["caught, existing check also names it"] += bool(got["old"])
            changes.append({"player": slug, "ts": r["ts"], "counted": counted, "ids": sorted(got["ids"])})
            for i in got["ids"]:
                by_id[i].append((slug, r["ts"], str(r.get("build")), got))
            patch.append(({"player": slug, "ts": r["ts"], "ids": sorted(got["ids"]), "is_multiplayer": bool(r.get("mp")),
                           "rebuild_would_republish": bool(got.get("clean"))}, game))
            seen["caught with a copy that passes"] += bool(got.get("clean"))
        before[slug], after[slug] = runs, marked

    for row, game in patch:
        row["partners"] = sorted(games.get(game, set()) - {row["player"]})

    rows = []
    for i, found in sorted(by_id.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        with_list = [g for *_, g in found if g["listed"]]
        common = set.intersection(*[g["mods"] for g in with_list]) - {"SlayMyStats"} if with_list else set()
        builds = sorted({b for _, _, b, _ in found})
        evidence = (["'-' namespace"] if "-" in i else []) + (
            [f"gameplay mod in all {len(with_list)} runs with a mod list: {', '.join(sorted(common)[:3])}"]
            if common else [])
        rows.append({"id": i, "runs": len(found), "players": len({s for s, *_ in found}), "builds": builds,
                     "withModList": len(with_list), "evidence": evidence})
    a, b = totals(before), totals(after)
    fa, fb = dict(figures(a)), dict(figures(b))
    live = args.site / "users" / "_stats.json.gz"
    report = {"seen": dict(seen), "ids": len(rows), "players": len({c["player"] for c in changes}),
              "before": headline(a), "after": headline(b),
              "liveTotals": headline(load(live)) if live.is_file() else None,
              "figuresChanged": sum(fa.get(k, 0) != fb.get(k, 0) for k in set(fa) | set(fb)),
              "noEvidence": [r["id"] for r in rows if not r["evidence"]]}
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "patch-list.json").write_text(json.dumps([row for row, _ in patch], indent=1), encoding="utf-8")
    (args.out / "report.json").write_text(json.dumps({**report, "idRows": rows, "changes": changes}, indent=1),
                                          encoding="utf-8")
    lines = [f"{k}: {v}" for k, v in report.items()] + ["", "id | runs | players | builds | with mod list | evidence"]
    lines += [f"{r['id']} | {r['runs']} | {r['players']} | {r['builds'][0]}..{r['builds'][-1]} | {r['withModList']} | "
              f"{'; '.join(r['evidence']) or '-'}" for r in rows]
    lines += ["", "player | start time | counted | ids"]
    lines += [f"{c['player']} | {c['ts']} | {c['counted']} | {' '.join(c['ids'])}" for c in changes]
    (args.out / "report.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "noEvidence"}, indent=1))
    print("ids with no evidence of a mod:", report["noEvidence"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
