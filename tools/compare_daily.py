"""Does the daily data check find what the full one (--all) finds, on one frozen snapshot?

    python tools/compare_daily.py --freeze DIR    download one snapshot into DIR (read only on AWS)
    python tools/compare_daily.py --data DIR      run daily_data_check.main() four times over it
    python tools/compare_daily.py --moved DIR     on a sample of DIR: do two moved rules give the full check's answer?

The four runs: full on the clean snapshot (stores a temp baseline), daily on the clean snapshot, then daily and
full, each from that baseline, on a copy with one fault planted for every site-wide rule, all at once, among them
a run removed from its month files that the site files still list. Exit 1 unless the clean runs agree (site-wide
and stored-total rules: checked, passed and failures; per-run rules: failures) their "nothing checked" lists
match, every rule has the same new failures in both, and each planted site-wide rule, site_totals and some per-run
rule have at least one. DIR holds private run data: keep it out of git.

--moved: a full check on a sample (whole players) stores a baseline in a temp home, wrong minutes and deck records are
planted in published files, and the baseline is told those files are unchanged and only `minutes` and `deck` moved.
Exit 1 unless the daily and full checks then give the same failures and both rules catch a planted run.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import gzip
import hashlib
import io
import json
import os
import random
import re
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import daily_data_check as ddc  # noqa: E402
import scoped_check  # noqa: E402

RUNS = ("full clean", "daily clean", "daily planted", "full planted")
HIDERS = ("hall", "op_runs", "showcase")  # the site files that could still list a run no longer published
LISTS = {"hall": "users/_hall.json.gz", "op_runs": "users/_op-runs.json.gz", "showcase": "users/_showcase.json.gz"}


def load_checks():
    import check_published
    ddc.cp = check_published
    return check_published


def site_rules(cp) -> list:
    """Worked out here, not asked of the daily check, so a rule it skips is still planted and compared."""
    return sorted(set(cp.BY_NAME) - scoped_check.per_run_rules() - set(scoped_check.STORED))


# -- freezing -----------------------------------------------------------------

def place(source: Path, target: Path) -> None:
    """A copy, as faults are planted in the snapshot's copies and the S3 cache must not change with them."""
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)


def freeze(folder: Path) -> int:
    import run_lock
    import worktree_setup
    load_checks()
    if (folder / "data").exists():
        print(f"{folder} already holds a snapshot")
        return 1
    folder.mkdir(parents=True, exist_ok=True)
    home = worktree_setup.main_checkout(ddc.ROOT)
    deploy_lock = run_lock.lock_dir(ddc.ROOT).parent / ddc.DEPLOY_LOCK
    cache = Path(__import__("os").environ.get("SMST_S3_CACHE") or ddc.cache_home.folder(ddc.ROOT))
    wait = lambda: ddc.wait_for_others(home, deploy_lock, print, __import__("time").sleep,
                                       __import__("time").monotonic)
    wait()
    shutil.rmtree(folder / "download", ignore_errors=True)  # a freeze that failed left it
    s3 = ddc.Watched(ddc.connect(), deploy_lock)
    data, aside = ddc.fetch_data(s3, cache, folder / "download", "first", ddc.now(), print, wait,
                                 place=place)
    ddc.write_votes(None, data, print)
    if not (data / "votes.json").is_file():
        print("the votes could not be counted; nothing frozen")
        return 1
    (folder / "aside_set.json").write_text(json.dumps(sorted(aside, key=repr)), encoding="utf-8")
    data.rename(folder / "data")
    shutil.rmtree(folder / "download", ignore_errors=True)
    print(f"frozen in {folder}: {s3.objects} objects fetched")
    return 0


# -- planting -----------------------------------------------------------------

def read(path: Path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def write(path: Path, doc) -> None:
    opener = gzip.open if path.suffix == ".gz" else open
    path.parent.mkdir(parents=True, exist_ok=True)
    with opener(path, "wt", encoding="utf-8") as f:
        json.dump(doc, f)


def rows_of(doc):
    """Every dict that names a run."""
    if isinstance(doc, dict):
        if "slug" in doc and "ts" in doc:
            yield doc
        for value in doc.values():
            yield from rows_of(value)
    elif isinstance(doc, list):
        for value in doc:
            yield from rows_of(value)


def months(data: Path):
    return sorted(data.glob("users/[!_]*/[0-9]*.json.gz"))


def hide_run(data: Path) -> tuple:
    """Removes from the month files a run the site files list (one in all three where there is one).
    ({(slug, ts)} removed, {rule: True} of the files that still list one of them)."""
    published = {(p.parent.name, r.get("ts")) for p in months(data) for r in read(p)["runs"]}
    listed = {name: {(r["slug"], r["ts"]) for r in rows_of(read(data / key))} & published
              for name, key in LISTS.items() if (data / key).is_file()}
    hidden: set = set()
    for name, mine in sorted(listed.items()):
        if mine and not mine & hidden:
            shared = [(sum(x in other for other in listed.values()), repr(x), x) for x in mine]
            hidden.add(max(shared)[2])
    for path in months(data):
        doc = read(path)
        kept = [r for r in doc["runs"] if (path.parent.name, r.get("ts")) not in hidden]
        if len(kept) != len(doc["runs"]):
            write(path, {**doc, "runs": kept})
    return hidden, {name: bool(mine & hidden) for name, mine in listed.items()}


def wrong_records(data: Path) -> int:
    """For the page rules: a few runs of each player whose published figures no longer match their run files."""
    coop = {(p.parent.name, int(ts)) for p in data.glob("users/*/_coop.json.gz")
            for ts in (read(p).get("runs") or {})}
    changed = 0
    per_player: dict = {}
    for path in months(data):
        doc, slug = read(path), path.parent.name
        for run in sorted(doc["runs"], key=lambda r: (slug, r.get("ts")) not in coop):
            if per_player.get(slug, 0) >= 6:
                break
            per_player[slug] = per_player.get(slug, 0) + 1
            changed += 1
            for field, add in (("mins", 977), ("goldGained", 99999)):
                if isinstance(run.get(field), (int, float)):
                    run[field] += add
            for field in ("finalDeck", "finalRelics"):
                if run.get(field):
                    run[field] = [*run[field], run[field][0]]
            for fight in run.get("fights") or []:
                for key, value in fight.items():
                    if key != "floor" and type(value) in (int, float):
                        fight[key] = value * 9 + 50
            for node in run.get("timeline") or []:  # the floors the run ratings are read from
                for key in ("dmg", "turns"):
                    if node.get("turns") and type(node.get(key)) in (int, float):
                        node[key] = node[key] * 3 + 7
            for offers in (run.get("cardsOffered") or {}).values():  # the Cards page's pick counts
                for offer in offers:
                    offer["picked"] = not offer.get("picked")
        write(path, doc)
    return changed


def edit(path: Path, change) -> bool:
    """Writes back what `change` altered. False when the file is not there or held nothing to alter."""
    if not path.is_file():
        return False
    doc = read(path)
    if not change(doc):
        return False
    write(path, doc)
    return True


def plant_data(data: Path, rules: list) -> tuple:
    """Plants the published-file faults in `data`. ({rule: planted}, the runs hidden)."""
    hidden, still_listed = hide_run(data)
    planted: dict = {}

    def some(rows, field, value):
        mine = [r for r in rows if field in r and (r["slug"], r["ts"]) not in hidden][:5]
        for row in mine:
            row[field] = value(row[field])
        return bool(mine)

    def coop(doc):
        links = list((doc.get("runs") or {}).values())
        for link in links[:3]:
            link["i"] = (link.get("i") or 0) + 7
        return bool(links)

    def votes(doc):
        doc.setdefault("feedback", []).append({"note": "planted", "plus_count": 1, "votes": 0,
                                               "reply_count": 0, "replies": 0})
        return True

    def months_listed(doc):  # player_files compares the months a profile lists with its runs
        doc.setdefault("months", {}).setdefault("1970-01", []).append(1)
        return True

    def seeds(doc):
        runs = doc.get("runs") or []
        for entry in runs[:5]:
            entry["c"] = "PLANTED"
        return bool(runs)

    def every(paths, change):
        return any([edit(p, change) for p in paths])

    def first(paths, change):
        return any(edit(p, change) for p in paths)

    def pack(doc):
        doc.setdefault("ruler", {})["planted"] = 1
        return True

    def demand(doc):
        doc["planted"] = 1
        return True

    faults = {
        "coop_links": lambda: first(sorted(data.glob("users/*/_coop.json.gz")), coop),
        "votes": lambda: edit(data / "votes.json", votes),
        "player_files": lambda: first(sorted(data.glob("users/[!_]*.json.gz")), months_listed),
        "seed_file": lambda: first(sorted(data.glob("users/*/_seeds.json.gz")), seeds),
        "mod_pack": lambda: edit(data / "mod/v1/pack.json.gz", pack),
        "fight_lines": lambda: edit(data / "users/_fight-demand.json.gz", demand),
        "hall": lambda: edit(data / LISTS["hall"], lambda d: some(list(rows_of(d)), "n", lambda v: v + 1000003)),
        "op_runs": lambda: edit(data / LISTS["op_runs"],
                                lambda d: some(list(rows_of(d)), "char", lambda v: "PLANTED")),
        "showcase": lambda: edit(data / LISTS["showcase"],
                                 lambda d: some(list(rows_of(d)), "char", lambda v: "PLANTED")),
    }
    for name, fault in faults.items():
        if name in rules:
            planted[name] = fault()
    pages = [n for n in rules if n.startswith("page_")]
    ok = wrong_records(data) > 0  # always: the per-run rules and site_totals are planted by it too
    planted.update(dict.fromkeys(pages, ok))
    for name in HIDERS:
        if name in rules:
            planted[f"hidden run in {name}"] = still_listed.get(name, False)
    return planted, hidden


def plant_inputs(folder: Path, rules: list, cp) -> tuple:
    """Faults for the rules whose truth is a repo file: copies in `folder`, which the rule is pointed at.
    ([(module, attribute, value)], {rule: planted})."""
    from number_checks import game_data
    patches, planted = [], {}
    if "card_table" in rules:
        planted["card_table"] = cp.CARD_SHOP.is_file()
        if planted["card_table"]:
            target = folder / "card_shop.json"
            write(target, {**read(cp.CARD_SHOP), "bases": "planted"})
            patches.append((cp, "CARD_SHOP", target))
    mine = [n for n in ("game_values", "debuff_list") if n in rules]
    if mine:
        root, copy = game_data.ROOT, folder / "root"
        names = [*game_data.DATA_FILES, "shop_prices.json", "relic_prices.json", "data_provenance.json",
                 "local_data/refresh_state.json", "infra/lambda/ingest/measured.py"]
        names += [p.relative_to(root).as_posix() for p in root.glob("game_builds/v*.json")]
        for name in names:
            if (root / name).is_file():
                (copy / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(root / name, copy / name)
        if "game_values" in mine:
            planted["game_values"] = edit(copy / "shop_prices.json",
                                          lambda d: d.update(default=(d.get("default") or 0) + 1) or True)
        if "debuff_list" in mine:
            source = copy / "infra/lambda/ingest/measured.py"
            text = source.read_text(encoding="utf-8") if source.is_file() else ""
            start = text.find("_DEBUFFS = frozenset(")
            quote = text.find('"""', start) if start >= 0 else -1
            planted["debuff_list"] = quote >= 0
            if quote >= 0:
                source.write_text(text[:quote + 3] + "PLANTED " + text[quote + 3:], encoding="utf-8")
        patches.append((game_data, "ROOT", copy))
    return patches, planted


# -- running ------------------------------------------------------------------

@contextlib.contextmanager
def patched(patches: list):
    before = [(m, a, getattr(m, a)) for m, a, _ in patches]
    try:
        for module, attribute, value in patches:
            setattr(module, attribute, value)
        yield
    finally:
        for module, attribute, value in before:
            setattr(module, attribute, value)


def canon(value) -> str:
    def plain(v):
        if isinstance(v, float):  # stored totals add up in another order
            return round(v, 6)
        if isinstance(v, dict):
            return {str(k): plain(x) for k, x in v.items()}
        if isinstance(v, (set, frozenset)):
            return sorted(map(plain, v), key=repr)
        if isinstance(v, (list, tuple)):
            return [plain(x) for x in v]
        return v
    return json.dumps(plain(value), sort_keys=True, default=str)


def run_once(data: Path, aside: set, home: Path, cache: Path, daily: bool, patches: list, workers: int) -> dict:
    """One daily_data_check.main() over a copy of `data`, with the temp `home`. What each rule gave."""
    result: dict = {"checked": None, "found": {}}

    def fetch_data(s3, cache_root, work, name, started, say, wait, timings=None, **source):
        served = work / f"{name}-0"
        shutil.copytree(data, served, dirs_exist_ok=True)
        # from the content, so a planted file has a new ETag as it would on S3
        etags = {p.relative_to(served).as_posix(): hashlib.md5(p.read_bytes()).hexdigest()
                 for top in ("users", "raw", "ids", "mod") for p in (served / top).rglob("*") if p.is_file()}
        (served / "etags.json").write_text(json.dumps(etags), encoding="utf-8")
        if not (served / "aside.json").is_file():  # the runs held back by file, which the baseline reads
            (served / "aside.json").write_text("{}", encoding="utf-8")
        listing = served / "listing.json"
        s3.modified.update(json.loads(listing.read_text(encoding="utf-8")) if listing.is_file() else {})
        s3.etags.update(etags)
        return served, set(aside)

    def no_aws():
        raise ddc.Failure("the comparison may not reach AWS")

    check, judge, item = ddc.check, scoped_check.judge, ddc.item

    def full(*a, **kw):
        out = check(*a, **kw)
        result["checked"], result["passed"] = out[0], out[1]
        return out

    def scoped(*a, **kw):
        out = judge(*a, **kw)
        result["checked"], result["passed"] = out["checked"], out["passed"]
        return out

    def noted(f):  # main calls this on every finding it counts as a failure
        row = canon([f["rule"], f["run"], f["ts"], f["field"], f["published"], f["expected"]])
        result["found"].setdefault(f["rule"], set()).add(row)
        return item(f)

    mine = [(ddc, "fetch_data", fetch_data), (ddc, "write_votes", lambda *a: None), (ddc, "connect", no_aws),
            (ddc, "connect_votes", no_aws), (ddc, "follow_live", lambda *a: ddc.Followed()), (ddc, "check", full),
            (ddc, "item", noted), (scoped_check, "judge", scoped)]
    said = io.StringIO()
    with patched([*patches, *mine]), contextlib.redirect_stdout(said):
        ddc.main([] if daily else ["--all"], client=object(), popup=lambda *a: None, workers=workers, home=home,
                 cache_root=cache, sleep=lambda s: None, deploy_lock=home / "no-deploy.lock")
    last = json.loads((ddc.results_dir(home) / "last.json").read_text(encoding="utf-8"))
    want = "daily" if daily else "all"
    if result["checked"] is None or last.get("mode") != want or str(last.get("reason")).startswith("could not"):
        print(said.getvalue()[-4000:])
        raise SystemExit(f"the {want} run did not finish as one: mode {last.get('mode')}, {last.get('reason')}")
    empty = re.search(r"nothing checked: ([\w, ]+)", str(last.get("reason")))
    result["empty"] = sorted(empty[1].split(", ")) if empty else []
    return result


def figures(result: dict, name: str) -> tuple:
    """(checked, passed, why not run) of one rule."""
    notes = sorted(canon(k) for k in result["checked"]
                   if isinstance(k, tuple) and k[0] in ("skipped", "could not run", "unfinished") and k[1] == name)
    return result["checked"][name], result["passed"][name], notes


def compare(folder: Path, workers: int = ddc.WORKERS) -> int:
    cp = load_checks()
    snapshot = folder / "data"
    if not (snapshot / "users").is_dir():
        print(f"{folder} holds no snapshot; make one with --freeze")
        return 1
    aside_file = folder / "aside_set.json"
    aside = {tuple(x) for x in json.loads(aside_file.read_text(encoding="utf-8"))} if aside_file.is_file() else set()
    rules = site_rules(cp)
    with tempfile.TemporaryDirectory(prefix="compare-daily-", ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp)
        faulty = tmp / "planted"
        shutil.copytree(snapshot, faulty)
        planted, hidden = plant_data(faulty, rules)
        patches, more = plant_inputs(tmp / "inputs", rules, cp)
        planted.update(more)
        results, base = {}, tmp / "home-clean"

        def go(label, data, home, daily, mine=()):
            print(f"running {label} ...", flush=True)
            results[label] = run_once(data, aside, home, tmp / f"cache-{len(results)}", daily, list(mine), workers)

        go("full clean", snapshot, base, False)
        for name in ("home-daily-clean", "home-daily-planted", "home-full-planted"):
            shutil.copytree(base, tmp / name)
        go("daily clean", snapshot, tmp / "home-daily-clean", True)
        go("daily planted", faulty, tmp / "home-daily-planted", True, patches)
        go("full planted", faulty, tmp / "home-full-planted", False, patches)

    found = {label: r["found"] for label, r in results.items()}
    new = {mode: {r.name: found[f"{mode} planted"].get(r.name, set()) - found[f"{mode} clean"].get(r.name, set())
                  for r in cp.RULES} for mode in ("full", "daily")}
    problems = []
    print(f"\n{'rule':<18} {'full clean':>22} {'daily clean':>22} {'full new':>9} {'daily new':>9}")
    print(f"{'':<18} {'checked/passed/failed':>22} {'checked/passed/failed':>22}")
    for rule in cp.RULES:
        name = rule.name
        cells = []
        for label in ("full clean", "daily clean"):
            n, ok, _ = figures(results[label], name)
            cells.append(f"{n}/{ok}/{len(found[label].get(name, ()))}")
        print(f"{name:<18} {cells[0]:>22} {cells[1]:>22} {len(new['full'][name]):>9} {len(new['daily'][name]):>9}")
        if found["full clean"].get(name, set()) != found["daily clean"].get(name, set()):
            problems.append(f"{name}: clean failures differ")
        if name in rules or name in scoped_check.STORED:
            a, b = figures(results["full clean"], name), figures(results["daily clean"], name)
            if a != b:
                problems.append(f"{name}: clean checked/passed differ: full {a}, daily {b}")
        if name in rules:
            if not planted.get(name):
                problems.append(f"{name}: NOT PLANTED, no input here to fault")
            if not new["full"][name] or not new["daily"][name]:
                problems.append(f"{name}: no new failure in {'full' if not new['full'][name] else 'daily'}")
        if new["full"][name] != new["daily"][name]:
            problems.append(f"{name}: planted new failures differ")
    for pair in ("clean", "planted"):
        a, b = results[f"full {pair}"]["empty"], results[f"daily {pair}"]["empty"]
        if a != b:
            problems.append(f"{pair} nothing checked differs: full {a}, daily {b}")
    per_run = scoped_check.per_run_rules() - set(scoped_check.SUBSET_PARTIAL)
    for what, names in (("a per-run rule", per_run), ("site_totals", {"site_totals"})):
        for mode in ("full", "daily"):
            if not any(new[mode].get(n) for n in names):
                problems.append(f"no new failure from {what} in {mode}")
    print(f"\nhidden runs (removed from the month files): {len(hidden)}")
    for name in HIDERS:
        if name in rules and not planted.get(f"hidden run in {name}"):
            problems.append(f"{name}: NOT PLANTED, it lists no published run to hide")
    for label in RUNS:  # rows only one side of a pair has, to look at
        other = label.replace("full", "daily") if "full" in label else label.replace("daily", "full")
        for name, rows in sorted(found[label].items()):
            for row in sorted(rows - found[other].get(name, set()))[:3]:
                print(f"only in {label}: {row[:200]}")
    for line in problems:
        print(f"DIFFERS: {line}")
    print("FAILED" if problems else "SAME: the daily check found what the full check found")
    return 1 if problems else 0


# -- rules whose code moved ---------------------------------------------------

# every rule that reads a planted field: one left unmoved would keep its answer from before the plant
MOVED = ("minutes", "deck", "floor_cards", "deck_history", "party_copies", "site_totals")
PLANTED = ("minutes", "deck")  # these two must each catch the planted runs
SAMPLE_RUNS, SEED, PLANT_FILES = 300, 1, 40


def tree_gb() -> float:
    """Private bytes of this process and everything it started (Windows)."""
    import ctypes
    from ctypes import wintypes as w

    class Entry(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD), ("heap", ctypes.c_size_t),
                    ("module", w.DWORD), ("threads", w.DWORD), ("ppid", w.DWORD), ("priority", ctypes.c_long),
                    ("flags", w.DWORD), ("exe", ctypes.c_char * 260)]

    class Memory(ctypes.Structure):
        _fields_ = [("cb", w.DWORD), ("faults", w.DWORD), ("sizes", ctypes.c_size_t * 9)]  # the last: private

    k = ctypes.WinDLL("kernel32")
    k.CreateToolhelp32Snapshot.restype = k.OpenProcess.restype = w.HANDLE
    k.Process32First.argtypes = k.Process32Next.argtypes = [w.HANDLE, ctypes.c_void_p]
    k.K32GetProcessMemoryInfo.argtypes = [w.HANDLE, ctypes.c_void_p, w.DWORD]
    k.CloseHandle.argtypes = [w.HANDLE]
    snap, entry, parents = k.CreateToolhelp32Snapshot(2, 0), Entry(size=ctypes.sizeof(Entry)), {}
    ok = k.Process32First(snap, ctypes.byref(entry))
    while ok:
        parents[entry.pid] = entry.ppid
        ok = k.Process32Next(snap, ctypes.byref(entry))
    k.CloseHandle(snap)
    mine, more = set(), {os.getpid()}
    while more:
        mine |= more
        more = {p for p, q in parents.items() if q in mine} - mine
    total = 0
    for pid in mine:
        handle = k.OpenProcess(0x1000, False, pid)
        if handle:
            memory = Memory(cb=ctypes.sizeof(Memory))
            if k.K32GetProcessMemoryInfo(handle, ctypes.byref(memory), memory.cb):
                total += memory.sizes[8]
            k.CloseHandle(handle)
    return total / 2**30


def measured(fn) -> tuple:
    """(what fn gave, wall seconds, peak GB sampled once a second)."""
    peak, done = [tree_gb()], threading.Event()

    def sample():
        while not done.wait(1):
            peak[0] = max(peak[0], tree_gb())

    thread = threading.Thread(target=sample, daemon=True)
    thread.start()
    started = time.perf_counter()
    try:
        out = fn()
    finally:
        done.set()
        thread.join()
    return out, time.perf_counter() - started, peak[0]


def sample_players(source: Path) -> set:
    """Slugs: the biggest player, every player of one co-op game, then others until SAMPLE_RUNS runs."""
    runs: dict = {}
    for path in months(source):
        runs.setdefault(path.parent.name, set()).update(r.get("ts") for r in read(path)["runs"])
    games = []
    for path in sorted(source.glob("users/*/_coop.json.gz")):
        slug = path.parent.name
        for ts, link in sorted((read(path).get("runs") or {}).items()):
            seats = [(slug, int(ts)), *((s["slug"], s["ts"]) for s in link.get("with") or [])]
            if len(seats) > 1 and all(t in runs.get(who, ()) for who, t in seats):
                games.append(sorted({who for who, _ in seats}))
    if not games:
        raise SystemExit("no complete co-op group in the snapshot")
    pick = random.Random(SEED)
    chosen = {max(sorted(runs), key=lambda s: len(runs[s])), *pick.choice(games)}
    others = sorted(set(runs) - chosen)
    pick.shuffle(others)
    added = 0
    for slug in others:
        if added >= SAMPLE_RUNS:
            break
        chosen.add(slug)
        added += len(runs[slug])
    print(f"sample: {len(chosen)} players, {sum(len(runs[s]) for s in chosen)} published runs")
    return chosen


def copy_sample(source: Path, target: Path, slugs: set) -> None:
    """The chosen players' files and the files of the whole site, as copies."""
    accounts = {p.name.removesuffix(".json.gz") for p in source.glob("ids/*.json.gz") if read(p).get("slug") in slugs}
    for path in sorted(source.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(source)
        top = rel.parts[0]
        if top == "raw" and rel.parts[1] not in accounts:
            continue
        if top == "ids" and rel.parts[1].removesuffix(".json.gz") not in accounts:
            continue
        if top == "users" and not rel.parts[1].startswith("_") and rel.parts[1].removesuffix(".json.gz") not in slugs:
            continue
        place(path, target / rel)


def plant_moved(data: Path, keys: dict) -> tuple:
    """Wrong minutes and deck in one run of some month files. (the files, {(slug, ts)}). Only files the baseline
    holds as passing: a file with a failing run must stay marked to be judged again."""
    files, planted = [], set()
    for path in months(data):
        if not keys.get(path.relative_to(data).as_posix()):
            continue
        doc = read(path)
        for run in doc["runs"]:
            if isinstance(run.get("mins"), (int, float)) and run.get("finalDeck"):
                run["mins"] += 977
                run["finalDeck"] = [*run["finalDeck"], run["finalDeck"][0]]
                write(path, doc)
                files.append(path)
                planted.add((path.parent.name, run.get("ts")))
                break
        if len(files) >= PLANT_FILES:
            break
    return files, planted


def compare_moved(folder: Path, workers: int = ddc.WORKERS) -> int:
    cp = load_checks()
    snapshot = folder / "data"
    if not (snapshot / "users").is_dir():
        print(f"{folder} holds no snapshot; make one with --freeze")
        return 1
    aside_file = folder / "aside_set.json"
    aside = {tuple(x) for x in json.loads(aside_file.read_text(encoding="utf-8"))} if aside_file.is_file() else set()
    with tempfile.TemporaryDirectory(prefix="compare-moved-", ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp)
        data, home = tmp / "data", tmp / "home-saved"
        copy_sample(snapshot, data, sample_players(snapshot))
        print("running the baseline (full check) ...", flush=True)
        run_once(data, aside, home, tmp / "cache-base", False, [], workers)
        saved = ddc.results_dir(home)
        base = scoped_check.load_baseline(saved)
        if base is None:
            print("the full check stored no baseline")
            return 1
        files, planted = plant_moved(data, base["keys"])
        if not files:
            print("no month file to plant in")
            return 1
        print(f"planted runs: {len(planted)}")
        base.update(hashes=scoped_check.rule_hashes(cp.BY_NAME), sources=scoped_check.rule_sources(cp.BY_NAME))
        for name in MOVED:
            base["hashes"][name] = "moved"
        for path in files:  # the ETag run_once gives the planted file, so the daily check does not open it
            base["keys"][path.relative_to(data).as_posix()] = hashlib.md5(path.read_bytes()).hexdigest()
        scoped_check.save_baseline(saved, base, {})
        results = {}
        for label, where, daily in (("daily", home, True), ("full", tmp / "home-full", False)):
            print(f"running {label} ...", flush=True)
            results[label], seconds, gb = measured(
                lambda: run_once(data, aside, where, tmp / f"cache-{label}", daily, [], workers))
            print(f"{label}: {seconds:.0f} s, peak {gb:.1f} GB", flush=True)
    daily, full = results["daily"], results["full"]
    for name in sorted({*daily["found"], *full["found"]}):
        if daily["found"].get(name) != full["found"].get(name):
            print(f"{name}: compared daily {(daily['checked'] or {}).get(name)}, full {(full['checked'] or {}).get(name)}")
    different = False
    for name in sorted({*daily["found"], *full["found"]}):
        a, b = daily["found"].get(name, set()), full["found"].get(name, set())
        # a sample is under some rules' minimums: the full check lists those as short, the daily check as not passed
        count = (full["checked"] or {}).get(name) or 0
        if count and count < cp.BY_NAME[name].least and count == (daily["checked"] or {}).get(name) \
                and not b and all("not passed since it failed" in row for row in a):
            print(f"{name}: both passes compared {count}, under its minimum of {cp.BY_NAME[name].least}")
            continue
        if a != b:
            different = True
            print(f"{name}: daily {len(a)}, full {len(b)}")
            for row in sorted(a ^ b)[:5]:
                print("  ", "daily only" if row in a else "full only", row[:200])
    if daily["empty"] != full["empty"]:
        different = True
        print(f"nothing checked differs: daily {daily['empty']}, full {full['empty']}")
    for name in PLANTED:
        for label, result in results.items():
            caught = {tuple(json.loads(row)[1:3]) for row in result["found"].get(name, ())} & planted
            print(f"{name}: {label} caught {len(caught)} of {len(planted)} planted runs")
            different |= not caught
    print("DIFFERENT" if different else "SAME")
    return 1 if different else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("--freeze", type=Path, metavar="DIR", help="download one snapshot into DIR")
    what.add_argument("--data", type=Path, metavar="DIR", help="compare the daily and full checks on DIR")
    what.add_argument("--moved", type=Path, metavar="DIR", help="two moved rules, daily against full, on a sample")
    args = ap.parse_args(argv)
    if args.moved:
        return compare_moved(args.moved.resolve())
    return freeze(args.freeze) if args.freeze else compare(args.data.resolve())


if __name__ == "__main__":
    from cpu_affinity import avoid_cpu0
    avoid_cpu0()
    sys.exit(main())
