"""The data check over only the runs that are new or changed, or over a named list of runs.

daily_data_check.py is the command; this is what it runs with no arguments and for --changed and --runs. Nothing here has its own
rules: it hands check_published and tools/number_checks the files of the chosen runs only.

The baseline (local_data/daily_data_check/baseline/) is what the last check saw of the runs that passed it
(a failing run is marked to be judged again, see settle): the ETag of every
users/, raw/ and ids/ key, which runs each file holds, a hash of each published record, what each run adds to
the totals, and a hash of each rule's code. A run is chosen when a file that holds it changed. A file of
unchanged runs only is never opened.

How each rule is run:
- rules that judge one run see the chosen runs only, as do the SUBSET_PARTIAL rules of a --changed or --runs check
  that judge each run on its own; PLAYER_WIDE ones also average over a player's runs, so they get every run of each
  chosen player. The daily check runs all SUBSET_PARTIAL rules over every run;
- STORED rules compare published totals with the stored per-run counts, less the old count of each changed
  run, plus its new one;
- the build-wide shop figures (TALLIED) are the stored per-run tallies, changed the same way;
- the daily check runs every other rule over every run, and compares every stored total, each time;
- for --changed and --runs every other rule is not run, and is named with the time it took in the last full check. One that did not pass
  the last time it ran is the exception: it stays failing, and is run over every run again when its code or
  anything it could read changes (see remember and data_stamp).
"""
from __future__ import annotations

import ast
import functools
import gzip
import hashlib
import json
import os
import pickle
import re
import shutil
import sys
import zlib
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from cpu_affinity import avoid_cpu0

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
SUBSET_PARTIAL = ("page_run", "modded_content", "field_coverage")  # their finish only adds the players up
PLAYER_WIDE = ("page_run",)  # its partial averages over all of a player's runs
ADDITIVE = ("act_totals", "card_since", "event_totals")  # finish sums {"totals", "gone"} partials
STORED = ("site_totals", *ADDITIVE, "player_list", "party_copies")
TALLIED = ("shop_replay", "card_replay", "shop_log", "card_verdict")
SOURCE_RULES = ("game_values", "debuff_list")  # they also read the decompiled game source, outside the repo
TOTALS_FILES = ("users/_stats.json.gz", "users/_stats_acts.json.gz", "users/_index.json.gz")
VERSION = 1


# -- the baseline -------------------------------------------------------------

def empty_index() -> dict:
    return {"v": VERSION, "keys": {}, "accounts": {}, "players": {}, "agg": {}, "hashes": {}, "seconds": {}}


def load_baseline(folder: Path):
    """The index of the last passing check, or None."""
    try:
        with gzip.open(folder / "baseline" / "index.pkl.gz", "rb") as f:
            index = pickle.load(f)
    except (OSError, EOFError, pickle.UnpicklingError):
        return None
    return index if index.get("v") == VERSION else None


def _player_file(pkey: str) -> str:
    return hashlib.sha256(pkey.encode()).hexdigest()[:24] + ".pkl.gz"


def load_contrib(folder: Path, pkey: str) -> dict:
    """{ts: {rule: what that run adds}} of one player."""
    path = folder / "baseline" / _player_file(pkey)
    if not path.is_file():
        return {}
    with gzip.open(path, "rb") as f:
        return pickle.load(f)


def _dump(path: Path, doc) -> None:
    with gzip.open(path, "wb", compresslevel=1) as f:
        pickle.dump(doc, f, pickle.HIGHEST_PROTOCOL)


def _carry(source: Path, target: Path) -> None:
    """The same file in the new folder. Never written into afterwards: both names are one file."""
    try:
        os.link(source, target)
    except OSError:
        shutil.copyfile(source, target)


def _holds(path: Path, runs: dict) -> bool:
    try:
        with gzip.open(path, "rb") as f:
            return pickle.load(f) == runs
    except (OSError, EOFError, pickle.UnpicklingError, zlib.error):
        return False


def save_baseline(folder: Path, index: dict, contribs: dict, fresh: bool = False) -> None:
    """Builds the folder aside and swaps it in, so a check that dies leaves the old one. `contribs` is
    {pkey: {ts: {rule: value}}} of the players looked at; `fresh` drops every other player's file. Only a
    player whose counts differ from the stored ones is written: the rest are hard links to the old files."""
    live, new, old = folder / "baseline", folder / "baseline.new", folder / "baseline.old"
    shutil.rmtree(new, ignore_errors=True)
    shutil.rmtree(old, ignore_errors=True)
    new.mkdir(parents=True)
    keep = {_player_file(p) for p in index["players"] if p not in contribs}
    if live.is_dir() and not fresh:
        for path in live.iterdir():
            if path.name in keep:
                _carry(path, new / path.name)
    for pkey, runs in contribs.items():
        name = _player_file(pkey)
        if _holds(live / name, runs):
            _carry(live / name, new / name)
        else:
            _dump(new / name, runs)
    _dump(new / "index.pkl.gz", index)
    if live.is_dir():
        os.replace(live, old)
    os.replace(new, live)
    shutil.rmtree(old, ignore_errors=True)


# -- what changed -------------------------------------------------------------

def record_hash(run: dict) -> str:
    return hashlib.sha256(json.dumps(run, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:20]


def month_hashes(records: list) -> dict:
    """{ts: hash} of every record at each ts, so one listed twice is a change."""
    at: dict = {}
    for r in records:
        at.setdefault(r.get("ts"), []).append(record_hash(r))
    return {ts: "+".join(sorted(found)) for ts, found in at.items()}


def read_gz(path: Path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def starts(path: Path) -> list:
    """The start_time of every run of one raw file."""
    out = set()
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            try:
                ts = json.loads(line).get("start_time")
            except (ValueError, AttributeError):
                continue
            if ts is not None:
                out.add(ts)
    return sorted(out)


def _mapped(fn, args: list, workers: int) -> list:
    if workers > 1 and len(args) > 4:
        with ProcessPoolExecutor(workers, initializer=avoid_cpu0) as pool:
            return list(pool.map(fn, *zip(*args)))
    return [fn(*a) for a in args]


def _player(index: dict, pkey: str, slug) -> dict:
    return index["players"].setdefault(pkey, {"slug": slug, "parser": None, "months": {}, "raw": {}, "accounts": []})


def all_runs(info: dict) -> set:
    return {ts for table in (info["months"], info["raw"]) for runs in table.values() for ts in runs}


def _mine(before: dict) -> dict:
    """`before` with a copy of every container a check writes into, so the loaded baseline stays as stored.
    The {ts: hash} of a month, a raw file's run list and the totals are shared: they are replaced, never
    written into (forget, _unrecord and _own)."""
    index = {**before, "accounts": dict(before["accounts"]),
             "players": {p: {**info, "months": dict(info["months"]), "raw": dict(info["raw"]),
                             "accounts": list(info["accounts"])} for p, info in before["players"].items()}}
    if "pending" in before:
        index["pending"] = dict(before["pending"])
    return index


def forget(index: dict, pkey: str, ts) -> None:
    """Drops a run from its player's month files."""
    months = index["players"].get(pkey, {}).get("months", {})
    for key, runs in months.items():
        if ts in runs:
            months[key] = {k: v for k, v in runs.items() if k != ts}


def update(before: dict, data: Path, etags: dict, workers: int = 0) -> tuple[dict, dict]:
    """(the index as it would be after this check, {pkey: {ts}} of the runs new or changed since `before`).
    Opens only the files whose ETag moved."""
    index = _mine(before)
    changed = sorted(k for k, tag in etags.items() if index["keys"].get(k) != tag)
    gone = sorted(set(index["keys"]) - set(etags))
    affected: dict = {}

    def mark(pkey, runs):
        affected.setdefault(pkey, set()).update(runs)

    def pkey_of(account):
        return index["accounts"].get(account) or f"account:{account}"

    for key in changed + gone:
        if not key.startswith("ids/"):
            continue
        account = key.split("/", 1)[1].removesuffix(".json.gz")
        was = pkey_of(account)
        slug = read_gz(data / key).get("slug") if key in etags else None
        if slug:
            index["accounts"][account] = slug
        else:
            index["accounts"].pop(account, None)
        if pkey_of(account) != was and was in index["players"]:  # its uploads moved to another profile
            info = index["players"][was]
            mine = [k for k in info["raw"] if k.split("/")[1] == account]
            moved = _player(index, pkey_of(account), slug)
            for k in mine:
                runs = info["raw"].pop(k)
                moved["raw"][k] = runs
                mark(was, runs)
                mark(pkey_of(account), runs)
    raws = [k for k in changed + gone if k.startswith("raw/")]
    read = [k for k in raws if k in etags]
    found = dict(zip(read, _mapped(starts, [(data / k,) for k in read], workers)))
    for key in raws:
        account = key.split("/")[1]
        pkey = pkey_of(account)
        info = _player(index, pkey, index["accounts"].get(account))
        if account not in info["accounts"]:
            info["accounts"].append(account)
        mark(pkey, info["raw"].pop(key, []))
        if key in etags:
            info["raw"][key] = found[key]
            mark(pkey, found[key])
    for key in changed + gone:
        parts = key.split("/")
        if parts[0] != "users" or parts[1].startswith("_"):
            continue
        if len(parts) == 2:  # the profile summary: a new parser means every record is to be looked at
            slug = parts[1].removesuffix(".json.gz")
            info = _player(index, slug, slug)
            parser = read_gz(data / key).get("parser") if key in etags else None
            if info["parser"] not in (None, parser):
                mark(slug, all_runs(info))
            info["parser"] = parser
            continue
        slug, name = parts[1], parts[2]
        if name.startswith("_"):
            continue
        info = _player(index, slug, slug)
        was = info["months"].pop(key, {})
        now = month_hashes(read_gz(data / key)["runs"]) if key in etags else {}
        if now:
            info["months"][key] = now
        mark(slug, {ts for ts in {*was, *now} if was.get(ts) != now.get(ts) and ts is not None})
    index["keys"] = dict(etags)
    return index, {k: v for k, v in affected.items() if v}


def place_scoped(index: dict, data: Path, folder: Path, chosen: dict, link) -> None:
    """A data folder holding only what the chosen runs need: their files, their players' side files and the
    files of the whole site."""
    def put(path: Path):
        if path.is_file():
            link(path, folder / path.relative_to(data))

    (folder / "users").mkdir(parents=True, exist_ok=True)
    for path in data.glob("*.json"):
        put(path)
    for path in [*data.glob("users/_*.json.gz"), *data.glob("mod/v1/*")]:
        put(path)
    for pkey, wanted in sorted(chosen.items()):
        info = index["players"].get(pkey)
        if not info:
            continue
        for table in (info["months"], info["raw"]):
            for key, runs in sorted(table.items()):
                if wanted & set(runs):
                    put(data / key)
        for account in info["accounts"]:
            put(data / "ids" / f"{account}.json.gz")
        if info["slug"]:
            (folder / "users" / info["slug"]).mkdir(exist_ok=True)
            put(data / "users" / f"{info['slug']}.json.gz")
            for path in (data / "users" / info["slug"]).glob("_*.json.gz"):
                put(path)


# -- what one run adds --------------------------------------------------------

def _contribute(folder: Path, slug, accounts: list, wanted: set, rules: set) -> dict:
    """{ts: {rule: value}} of one player's published runs, by the rules' own partial functions."""
    import check_published as cp
    from number_checks.base import Player

    pubs = dict(cp.published_runs(folder, slug)) if slug else {}
    copies, account_of = {}, {}
    for account in sorted(accounts):
        if (folder / "raw" / account).is_dir():
            for ts, docs in cp.raw_runs(folder, account, ())[0].items():
                copies.setdefault(ts, []).extend(docs)
                account_of[ts] = account
    out = {}
    for ts in sorted(wanted & set(pubs), key=str):
        pub, values = pubs[ts], {}
        doc = cp.published_copy(copies[ts]) if copies.get(ts) else None
        if doc is not None and cp.why_unpublishable(doc):
            doc = None
        seat = cp.seat_of(doc, account_of[ts]) if doc is not None else None
        if "site_totals" in rules:
            totals = Counter()
            cp.add_to_totals(totals, pub, slug)
            values["site_totals"] = dict(totals)
        for name in (*ADDITIVE, "player_list", "party_copies"):
            if name not in rules:
                continue
            player = Player(slug, account_of.get(ts), slug, folder, {ts: pub}, {ts: doc} if doc else {},
                            {ts: seat} if doc else {}, {ts: copies.get(ts, [])})
            values[name] = cp.BY_NAME[name].partial(player)
        out[ts] = values
    return out


def contributions(index: dict, folder: Path, chosen: dict, rules: set, workers: int = 0) -> dict:
    """{pkey: {ts: {rule: value}}} of the chosen runs that are published."""
    import check_published as cp
    keys = sorted(k for k in chosen if k in index["players"])
    args = [(folder, index["players"][k]["slug"], index["players"][k]["accounts"], chosen[k], rules) for k in keys]
    if workers > 1 and len(args) > 4:
        with ProcessPoolExecutor(workers, initializer=cp._start_worker, initargs=(None,)) as pool:
            found = list(pool.map(_contribute, *zip(*args)))
    else:
        found = [_contribute(*a) for a in args]
    return dict(zip(keys, found))


def _own(parent: dict, key, owned: dict | None) -> dict:
    """The dict at parent[key], made if absent, to be written into. With `owned` (the dicts this check already
    copied, by id) one still shared with the loaded baseline is copied first, once."""
    child = parent.get(key)
    if child is None or (owned is not None and id(child) not in owned):
        child = dict(child or {})
        if owned is not None:
            owned[id(child)] = child
        parent[key] = child
    return child


def _add(into: dict, more: dict, sign: int, owned: dict | None = None) -> None:
    """Adds counts (numbers or lists of them, dicts nested) into `into`, dropping what comes to nothing."""
    for key, value in more.items():
        if isinstance(value, dict):
            _add(_own(into, key, owned), value, sign, owned)
            continue
        if isinstance(value, (list, tuple)):
            have = into.get(key) or [0] * len(value)
            total = [a + sign * b for a, b in zip(have, value)]
            empty = not any(total)
        else:
            total = into.get(key, 0) + sign * value
            empty = abs(total) < 1e-6
        if empty:
            into.pop(key, None)
        else:
            into[key] = total


def move(agg: dict, pkey: str, ts, values: dict, sign: int, owned: dict | None = None) -> None:
    """Adds (sign 1) or takes out (sign -1) what one run contributes. `owned` as in _own."""
    for rule, value in values.items():
        if rule == "player_list":
            runs = _own(_own(agg, rule, owned), pkey, owned)
            if sign > 0:
                runs[ts] = value
            else:
                runs.pop(ts, None)
        elif rule == "party_copies":
            for item in value:
                game = _own(_own(agg, rule, owned), item[0], owned)
                if sign > 0:
                    game[pkey, ts] = item
                else:
                    game.pop((pkey, ts), None)
        else:  # counts: site_totals, the ADDITIVE rules and "tally"
            _add(_own(agg, rule, owned), value, sign, owned)


def tallies(keep: dict) -> dict:
    """{(slug, ts): tally} out of what check_published.check kept."""
    import check_published as cp
    return {(slug, ts): value for (name, slug), runs in keep.items() if name == cp.RUN_TALLY
            for ts, value in runs.items()}


def build_contribs(index: dict, data: Path, rules: set, per_run_tallies: dict, workers: int) -> dict:
    """Every run's contribution from a full data folder, for a new baseline."""
    chosen = {pkey: all_runs(info) for pkey, info in index["players"].items()}
    contribs = contributions(index, data, chosen, rules, workers)
    if rules & set(TALLIED):
        for (pkey, ts), value in per_run_tallies.items():
            if pkey in contribs:
                contribs[pkey].setdefault(ts, {})["tally"] = value
    return contribs


def aggregate(contribs: dict) -> dict:
    agg: dict = {}
    for pkey, runs in sorted(contribs.items()):
        for ts, values in runs.items():
            move(agg, pkey, ts, values, 1)
    return agg


def settle(index: dict, chosen: dict, bad: list, broken: set) -> None:
    """Records the passing runs only. A failing run keeps its counts in the totals but gets a hash and a file
    ETag that match nothing, so the next check judges it again; a deleted one is still seen as removed. `bad`
    are the failing findings, `broken` the rules that crashed, skipped or ran out of time: a run they did not
    judge has not passed. A failing total sets recheck_totals. A failing run's findings are kept in `pending`,
    whatever files hold it, until it is judged again from an upload and passes."""
    everything = {(k, ts) for k, runs in chosen.items() for ts in runs}
    held, failing, recheck = _failing(index, everything, bad, broken)
    pending = index.setdefault("pending", {})
    for pkey, ts in everything - held:
        if uploaded(index, pkey, ts):
            pending.pop((pkey, ts), None)
    pending.update(failing)
    _unrecord(index, held)
    index["recheck_totals"] = recheck


def hold(index: dict, bad: list, broken: set) -> None:
    """The failures of a check that stores no baseline (--all --rules that did not pass), added to the stored one:
    as settle, but nothing passes, so what other rules left to be judged again stays."""
    per, sums = per_run_rules(), {*STORED, *TALLIED}
    everything = {(k, ts) for k, info in index["players"].items() for ts in all_runs(info)}
    held, failing, recheck = _failing(index, everything, [f for f in bad if f["rule"] in per | sums], broken)
    pending = index.setdefault("pending", {})
    for x, findings in failing.items():
        pending[x] = pending.get(x, []) + [f for f in findings if f not in pending.get(x, [])]
    _unrecord(index, held)
    index["recheck_totals"] = bool(index.get("recheck_totals")) or recheck


def _failing(index: dict, everything: set, bad: list, broken: set) -> tuple:
    """(the runs not to record, {run: its findings}, whether the totals have to be compared again)."""
    per, sums = per_run_rules(), {*STORED, *TALLIED}
    held = set(everything) if broken & per else set()
    recheck = bool(broken & sums)
    failing: dict = {}
    for f in bad:
        mine = set()
        if f["ts"] is not None:
            mine = {(k, f["ts"]) for k in index["players"]
                    if k == f["run"] or (f["run"] == "no-profile" and k.startswith("account:"))}
        elif f["rule"] in sums:
            recheck = True
        elif f["rule"] in per and not nameless(index["players"], f):  # a player's: every run of theirs
            mine = {x for x in everything if x[0] == f["run"]} or everything
        held |= mine
        for x in mine:
            failing.setdefault(x, []).append(f)
    return held, failing, recheck


def nameless(players, f: dict) -> bool:
    """A per-run rule's failure that names no run and no known player. It holds no run: remember_nameless keeps it."""
    if f["ts"] is not None or f["rule"] not in per_run_rules() or f["run"] in players:
        return False
    return not (f["run"] == "no-profile" and any(k.startswith("account:") for k in players))


def remember_nameless(failed: dict, players, ran_full: set, checked, bad: list, broken: set, skipped: set,
                      date: str) -> dict:
    """{rule: {"findings", "date"}} of the nameless failures. `ran_full` are the rules this check ran over every
    run: only such a run, passing, removes one. What a check of some runs finds is added to what is stored."""
    out = dict(failed)
    for name in {*out, *(f["rule"] for f in bad if nameless(players, f))}:
        mine = [f for f in bad if f["rule"] == name and nameless(players, f)]
        if mine:
            same = lambda f: (f["run"], f["field"], f["version"])
            old = [] if name in ran_full else out.get(name, {}).get("findings", [])
            new = {same(f) for f in mine}
            out[name] = {"findings": [*(f for f in old if same(f) not in new), *mine], "date": date}
        elif (name in ran_full and checked[name] and name not in broken and name not in skipped
              and not any(f["rule"] == name for f in bad)):
            out.pop(name, None)
    return out


def _unrecord(index: dict, held: set) -> None:
    """Gives the runs a hash and a file ETag that match nothing."""
    wanted: dict = {}
    for pkey, ts in held:
        wanted.setdefault(pkey, set()).add(ts)
    for pkey, runs in wanted.items():
        info = index["players"].get(pkey) or {"months": {}, "raw": {}}
        in_months = set()
        for key, month in info["months"].items():
            if mine := runs & month.keys():
                info["months"][key] = {**month, **dict.fromkeys(mine, "")}
                index["keys"][key] = ""
                in_months |= mine
        for key, listed in info["raw"].items():
            if (runs - in_months) & set(listed):
                index["keys"][key] = ""


def remember(failed: dict, ran: set, checked, bad: list, broken: set, skipped: set) -> dict:
    """{rule: its findings} of the rules scoped mode does not run that have not passed since they failed. `ran`
    are the rules this check ran, `broken` those of them that crashed, ran out of time or checked nothing. A
    skipped rule (`skipped`) failed nothing, but does not pass either. A rule leaves only by running and passing."""
    out, unscoped = dict(failed), set(unscoped_rules())
    for name in ran & (unscoped | set(out)):
        mine = [f for f in bad if f["rule"] == name]
        if mine or name in broken:
            out[name] = mine or out.get(name) or [{
                "rule": name, "run": "_site", "ts": None, "version": "all", "field": "not passed since it failed",
                "published": "not judged", "expected": "a passing run", "exception": None, "unjudged": None}]
        elif checked[name] and name not in skipped:
            out.pop(name, None)
    return out


def remember_stored(failed: dict, checked, bad: list, broken: set, skipped: set, date: str) -> dict:
    """{rule: {"findings", "date"}} of the STORED rules that have not passed since they failed, kept apart from
    remember's: a stale rule is not compared, and must still fail. One leaves only by being compared and passing."""
    out = dict(failed)
    for name in STORED:
        mine = [f for f in bad if f["rule"] == name]
        if mine:
            out[name] = {"findings": mine, "date": date}
        elif checked[name] and name not in broken and name not in skipped:
            out.pop(name, None)
    return out


def uploaded(index: dict, pkey: str, ts) -> bool:
    return any(ts in runs for runs in index["players"].get(pkey, {}).get("raw", {}).values())


# -- rule code ----------------------------------------------------------------

def _stamp(path) -> list:
    stat = os.stat(path)
    return [stat.st_mtime_ns, stat.st_size]


@functools.lru_cache(maxsize=None)
def _module(path: Path, stamp: tuple = ()):
    """(top-level definitions {name: source}, their nodes, imports {name: (file, name or None)}). `stamp` is the
    file's, so a changed file is read again."""
    source = path.read_text(encoding="utf-8-sig")
    defs, nodes, imports = {}, {}, {}

    def file_of(dotted):
        for base in (path.parent, TOOLS, ROOT, TOOLS / "power_curve", ROOT / "infra" / "lambda" / "ingest"):
            found = base.joinpath(*dotted.split("."))
            if found.with_suffix(".py").is_file():
                return found.with_suffix(".py")
        return None

    for node in ast.parse(source).body:
        if isinstance(node, ast.Import):
            for a in node.names:
                if found := file_of(a.name):
                    imports[a.asname or a.name] = (found, None)
        elif isinstance(node, ast.ImportFrom) and node.module:
            for a in node.names:
                if found := file_of(f"{node.module}.{a.name}"):
                    imports[a.asname or a.name] = (found, None)
                elif found := file_of(node.module):
                    imports[a.asname or a.name] = (found, a.name)
        else:
            targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
            names = [node.name] if hasattr(node, "name") else [t.id for t in targets if isinstance(t, ast.Name)]
            for name in names:
                defs[name] = ast.get_source_segment(source, node)
                nodes[name] = node
    return defs, nodes, imports


def closure(path: Path, names: list) -> dict:
    """{(file, name): source} of the named definitions and everything of the repo they use."""
    out, todo = {}, [(path, n) for n in names]
    while todo:
        file, name = todo.pop()
        if (file, name) in out or name in ("RULES", "BY_NAME"):
            continue
        if name is None:
            out[file, name] = file.read_text(encoding="utf-8-sig")
            continue
        defs, nodes, imports = _module(file, tuple(_stamp(file)))
        if name in imports:
            todo.append(imports[name])
            continue
        if name not in defs:
            continue
        out[file, name] = defs[name]
        attributed = set()
        for node in ast.walk(nodes[name]):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in imports \
                    and imports[node.value.id][1] is None:
                attributed.add(id(node.value))
                todo.append((imports[node.value.id][0], node.attr))
        todo += [(file, n.id) for n in ast.walk(nodes[name]) if isinstance(n, ast.Name) and id(n) not in attributed]
    return out


def _functions(rule) -> list:
    """(file, name) of the functions a rule runs."""
    import check_published as cp
    own = {"completeness": ["check_player"], "site_totals": ["add_to_totals", "compare_totals", "slot_identities",
                                                            "fastest_wins"],
           "answer_key": ["check_key"], "card_table": ["card_table_findings"]}
    if rule.name in own:
        return [(Path(cp.__file__), n) for n in own[rule.name]]
    found = [rule.fn, rule.partial, rule.finish, *(f for _, f in (*rule.exceptions, *rule.faults))]
    out = []
    for fn in filter(None, found):
        code = getattr(fn, "__code__", None)
        if code is None:
            continue
        name = None if fn.__name__ == "<lambda>" or "<locals>" in fn.__qualname__ else fn.__name__
        out.append((Path(code.co_filename), name))
    return out


@functools.lru_cache(maxsize=None)
def _file_hash(path: Path, changed_ns: int, size: int) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# The walk over a rule's code is the slow part, so its result is kept, in this process and in a file, under the
# stamps of everything it could have read: any Python file of the repo and each input file.
_parts: dict = {}  # {key: [code hash, {input: content hash}, rule hash, {code file: stamp}]}
_used: set = set()
_parts_file: Path | None = None


def open_rule_cache(folder: Path, read: bool) -> None:
    """Keeps rule hashes in `folder` between runs. Without `read` (a full check) every one is worked out again."""
    global _parts_file
    _parts_file = folder / "rule_parts.json"
    _parts.clear()
    _used.clear()
    if read:
        try:
            _parts.update(json.loads(_parts_file.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass


def save_rule_cache() -> None:
    """Writes what this run used. Failing to only costs the next run the time."""
    if _parts_file is None or not _used:
        return
    aside = _parts_file.with_suffix(".new")
    try:
        aside.write_text(json.dumps({k: _parts[k] for k in sorted(_used)}), encoding="utf-8")
        os.replace(aside, _parts_file)
    except OSError:
        pass


def _code_stamp() -> str:
    """Moves when any Python file a rule's code could come from is added, removed or changed."""
    files = [*ROOT.glob("*.py"), *TOOLS.rglob("*.py"), *(ROOT / "infra" / "lambda").rglob("*.py"),
             *(ROOT / "infra" / "slay_my_stats").rglob("*.py")]
    return _short([sys.version, sorted((str(f), _stamp(f)) for f in files)])


def _rule_parts(rule, code_stamp: str = "") -> list:
    """[hash of its list of inputs and the code it runs, {input file: content hash}, the rule's hash, ...]."""
    from number_checks.registry import needs_of
    functions = [(path.resolve(), name) for path, name in _functions(rule) if path.is_file()]
    needs, found = list(needs_of(rule)), []
    for pattern in needs:
        for file in ROOT.glob(pattern + "/*" if pattern.endswith("**") else pattern):
            if file.is_file():
                found.append((file, _stamp(file)))
    key = _short([code_stamp or _code_stamp(), str(ROOT), rule.name, needs,
                  [(str(path), name, _stamp(path)) for path, name in functions],
                  sorted((str(file), stamp) for file, stamp in found)])
    held = _parts.get(key)
    if held is None or not all(os.path.isfile(f) and _stamp(f) == stamp for f, stamp in held[3].items()):
        parts, code = {}, set()
        for path, name in functions:
            for (file, what), source in closure(path, [name]).items():
                parts[file.name, what or ""] = source
                code.add(file)
        # Python the closure holds counts by what is used of it; run.py builds pages, so it counts whole
        inputs = {file.relative_to(ROOT).as_posix(): _file_hash(file, *stamp) for file, stamp in found
                  if file.suffix != ".py" or file.name == "run.py" or file.resolve() not in code}
        source = sorted((*k, v) for k, v in parts.items())
        held = _parts[key] = [_short([needs, source]), inputs, _short([needs, source, sorted(inputs.items())]),
                              {str(file): _stamp(file) for file in code}]
    _used.add(key)
    return held


def _short(doc) -> str:
    return hashlib.sha256(json.dumps(doc).encode()).hexdigest()[:20]


def rule_hash(rule, code_stamp: str = "") -> str:
    """Moves when the code the rule runs, its list of inputs, or the content of one changes."""
    return _rule_parts(rule, code_stamp)[2]


def rule_sources(names) -> dict:
    """{rule: what its hash is made of}, so a moved hash can be named."""
    import check_published as cp
    out, stamp = {}, _code_stamp()
    for name in sorted(names):
        code, inputs = _rule_parts(cp.BY_NAME[name], stamp)[:2]
        out[name] = {"code": code, "inputs": dict(inputs)}
    return out


def why_stale(name: str, baseline) -> str:
    """Why the stored counts of a rule cannot be used."""
    if baseline is None:
        return "no baseline"
    if name not in baseline["hashes"]:
        return "no counts stored for it yet"
    old = baseline.get("sources", {}).get(name)
    if not old:
        return "its code or an input file changed (this baseline does not record which)"
    now = rule_sources([name])[name]
    files = sorted(k for k in {*old["inputs"], *now["inputs"]} if old["inputs"].get(k) != now["inputs"].get(k))
    why = []
    if files:
        why.append(f"input file changed: {', '.join(files[:5])}"
                   + (f" and {len(files) - 5} more" if len(files) > 5 else ""))
    if old["code"] != now["code"]:
        why.append("its code changed")
    return "; ".join(why)


def rule_hashes(names) -> dict:
    import check_published as cp
    stamp = _code_stamp()
    return {n: rule_hash(cp.BY_NAME[n], stamp) for n in sorted(names)}


# -- rules not judged again ---------------------------------------------------

def source_stamp() -> str:
    """Moves when anything SOURCE_RULES read outside the downloaded data does: the source folder, and the path,
    size and time of its C# files and of the files that say which game version it is."""
    from number_checks import game_data
    pck = Path(game_data.SOURCE) if game_data.SOURCE else game_data.find_pck_root()
    log = pck / "gdre_export.log"
    files = [*(pck / "src" / "Core" / "Models").rglob("*.cs"), pck / "release_info.json", log,
             game_data.ROOT / "local_data" / "refresh_state.json",
             *(pck / "localization" / "eng" / f"{name}.json" for name in ("relics", "potions"))]
    if log.is_file():  # the installed game the log names
        opened = re.search(r"^Opening file: (.+\.pck)\s*$", log.read_text(encoding="utf-8", errors="replace"), re.M)
        if opened:
            files += [Path(opened[1]), Path(opened[1]).parent / "release_info.json"]
    found = []
    for file in sorted(files):
        if file.is_file():
            stat = file.stat()
            name = file.relative_to(pck) if file.is_relative_to(pck) else file.resolve()
            found.append((name.as_posix(), stat.st_size, stat.st_mtime_ns))
    return _short([str(pck.resolve()), found])


def data_stamp(data: Path) -> dict:
    """What a rule run over every run could read of the downloaded `data`: the ETag of every file, the upload
    times (listing.json) and the vote counts. And the game source, for SOURCE_RULES."""
    read = lambda name: (data / name).read_text(encoding="utf-8") if (data / name).is_file() else None
    import check_published as cp
    votes = read("votes.json") if "votes" in cp.BY_NAME else None  # only --all writes it for no such rule
    return {"data": _short([sorted(json.loads(read("etags.json")).items()), read("listing.json")]),
            "votes": None if votes is None else _short(votes),
            "source": source_stamp() if set(SOURCE_RULES) & set(cp.BY_NAME) else None}


def judged_as(rules, ran, checked, hashes: dict, stamp: dict, date: str) -> dict:
    """{rule: what it was judged on} of those of `ran` that gave an answer."""
    import check_published as cp
    lost = {k[1] for k in checked if isinstance(k, tuple) and k[0] in (cp.SKIPPED, cp.CRASHED, cp.UNFINISHED)}
    out = {n: v for n, v in rules.items() if n not in ran}
    for n in ran:
        if n in hashes and n not in lost:
            read = {k: v for k, v in stamp.items() if k != "source" or n in SOURCE_RULES}
            out[n] = {"hash": hashes[n], **read, "date": date}
    return out


def _same_answer(name: str, was, code: str, stamp: dict, listed: bool) -> bool:
    """A listed check counts no votes, so it goes by everything else."""
    return bool(was) and was["hash"] == code and was["data"] == stamp["data"] and (
        name not in SOURCE_RULES or was.get("source") == stamp["source"]) and (
        listed or was["votes"] == stamp["votes"])


# -- judging ------------------------------------------------------------------

def per_run_rules() -> set:
    import check_published as cp
    return {r.name for r in cp.RULES if r.fn or r.name in ("completeness", "answer_key", *SUBSET_PARTIAL)}


def unscoped_rules() -> list:
    import check_published as cp
    return sorted({r.name for r in cp.RULES} - per_run_rules() - set(STORED))


def _totals_findings(data: Path, agg: dict) -> tuple[list, int]:
    """(failures of the site totals, figures compared): every figure, whichever runs changed."""
    import check_published as cp
    stats = cp.read_gz(data / "users" / "_stats.json.gz")
    path = data / "users" / "_stats_acts.json.gz"
    acts = cp.read_gz(path) if path.is_file() else None
    counted = Counter(agg)
    compared, notes = cp.compare_totals(stats, acts, counted)
    candidates = [k for k in counted if isinstance(k, tuple) and k[0] == "fastestWin"]
    found, n = [], 0
    for figures in (compared, cp.slot_identities(stats, acts), cp.fastest_wins(stats, candidates)):
        for key, got, want in figures:
            n += 1
            if got != want and not (key.endswith("minutes") and abs(got - want) <= 0.5):
                found.append({"rule": "site_totals", "run": "_stats", "ts": None, "version": "all", "field": key,
                              "published": got, "expected": want, "exception": None, "unjudged": None})
    return found + notes, n


def _listed(index: dict, info: dict) -> bool:
    """Whether a full check reads this player, as check_published.players does: an upload folder that names the
    profile, or a users/<slug>/ folder. A published month is not needed."""
    folder = f"users/{info['slug']}/"
    return bool(info["raw"]) or any(k.startswith(folder) for k in index["keys"])


def _stored_findings(data, index, agg, rules, checked, passed, found) -> None:
    """The STORED rules over the stored counts. Reads the published site files, and no run's files."""
    import check_published as cp
    if "site_totals" in rules:
        with cp._guarded(checked, "site_totals"):
            bad, n = _totals_findings(data, agg.get("site_totals", {}))
            checked["site_totals"] += n
            passed["site_totals"] += n - len([f for f in bad if not f["unjudged"]])
            found += bad
    for name in (*ADDITIVE, "player_list", "party_copies"):
        if name not in rules:
            continue
        if name in ADDITIVE:
            partials = {"_": {"totals": {}, "gone": {}, **agg.get(name, {})}}
        elif name == "player_list":
            runs = agg.get(name, {})
            partials = {info["slug"]: {k: [x for ts in sorted(runs.get(p, {})) for x in runs[p][ts][k]]
                                       for k in ("rows", "gone")}
                        for p, info in index["players"].items() if info["slug"] and _listed(index, info)}
        else:
            partials = {}
            for game in sorted(agg.get(name, {}), key=repr):
                for (pkey, _), item in sorted(agg.get(name, {}).get(game, {}).items(), key=repr):
                    partials.setdefault(pkey, []).append(item)
        cp._finish(data, cp.BY_NAME[name], partials, checked, passed, found)


def _tally_findings(agg: dict, touched: list, rules: set, checked) -> list:
    """The build-wide shop figures over the stored tallies, for the builds and logs the changed runs feed."""
    import check_published as cp
    total = Counter(agg.get("tally", {}))
    builds = lambda kind: {k[1] for value in touched for k in value if k[0] == kind}
    found = []
    with cp._guarded(checked, "shop_replay"):
        if "shop_replay" in rules:
            found += [f for f in cp.replay_findings(total) if f["version"] in builds(cp.REPLAY)]
    with cp._guarded(checked, "card_replay"):
        if "card_replay" in rules:
            found += [f for f in cp.card_replay_findings(total) if f["version"] in builds(cp.CARD_REPLAY)]
    with cp._guarded(checked, "shop_log"):
        if "shop_log" in rules and builds(cp.SHOPLOG):
            found += cp.shop_log_findings(total)
    if "card_verdict" in rules and builds(cp.CARD_VERDICT) and cp.unproven_share(rules, total, check_least=True):
        unsure, rows = cp.unproven_share(rules, total, check_least=True)
        found.append({"rule": "card_verdict", "run": "_builds", "ts": None, "version": "all",
                      "field": "rows unproven", "published": f"{unsure} of {rows}",
                      "expected": f"at most {cp.CARD_UNSURE_MOST:.2%}", "exception": None, "unjudged": None})
    return found


def judge(folder: Path, work: Path, data: Path, etags: dict, baseline, explicit: dict | None,
          workers: int, link, say, daily: bool = False) -> dict:
    """One scoped check of the downloaded `data`. `baseline` is the stored index or None (only with an explicit
    list); `explicit` {slug: {ts}} or None for the runs new or changed since the baseline. Returns checked,
    passed, found, the runs chosen, and what saving the baseline takes. `daily` also runs every site-wide rule
    over every run and compares every stored total."""
    import check_published as cp
    before = baseline or empty_index()
    if baseline is None:  # an explicit list with no baseline: find the files of the named players only
        slugs = set(explicit)
        accounts = {p.name.removesuffix(".json.gz") for p in data.glob("ids/*.json.gz")
                    if read_gz(p).get("slug") in slugs}
        etags = {k: v for k, v in etags.items()
                 if (k.startswith("ids/") and k.split("/", 1)[1].removesuffix(".json.gz") in accounts)
                 or (k.startswith("raw/") and k.split("/")[1] in accounts)
                 or (k.startswith("users/") and k.split("/")[1].removesuffix(".json.gz") in slugs)}
    index, changed = update(before, data, etags, workers)
    chosen = {k: set(v) for k, v in (changed if explicit is None else explicit).items()}
    if explicit is not None:
        for slug, runs in chosen.items():
            known = all_runs(index["players"].get(slug) or {"months": {}, "raw": {}})
            if runs - known:
                raise ValueError(f"no published or uploaded run {slug}:{sorted(runs - known)[0]}")
    whole = set(SUBSET_PARTIAL) & set(cp.BY_NAME)
    wide = set() if daily else set(PLAYER_WIDE) & set(cp.BY_NAME)
    names = per_run_rules() - wide - (whole if daily else set())
    checked, passed, found, keep = Counter(), Counter(), [], {}
    scoped = work / "scoped"
    place_scoped(index, data, scoped, chosen, link)
    if chosen:
        only = {k.removeprefix("account:"): v for k, v in chosen.items()}
        # a worker pool costs seconds to start: only as many as there are players
        checked, passed, found = cp.check(scoped, None, names, None, min(workers, len(only)) if len(only) > 1 else 0,
                                          only=only, keep=keep)
        if wide:
            theirs = {k.removeprefix("account:"): all_runs(index["players"][k]) for k in chosen if k in index["players"]}
            c, p, f = cp.check(data, None, wide, None, min(workers, len(theirs)) if len(theirs) > 1 else 0, only=theirs)
            checked, passed, found = checked + c, passed + p, found + f
    if explicit is None:  # a failing run whose files are gone cannot be judged: it still fails
        for (pkey, ts), findings in sorted(index.get("pending", {}).items(), key=repr):
            if not uploaded(index, pkey, ts):
                found = [*found, *(f for f in findings if f not in found)]
    # a rule scoped mode does not run, not passed since it failed: run over every run again once its code or
    # anything it could read changed. Until then it would give the same answer, so its stored failure stands
    hashes, stamp = rule_hashes(cp.BY_NAME), data_stamp(data)
    failed = set(index.get("failed_rules", {})) & set(cp.BY_NAME)
    again, unpassed = {n for n in failed if not _same_answer(
        n, index.get("judged", {}).get(n), hashes[n], stamp, explicit is not None)}, set()
    if daily:
        again = set(unscoped_rules()) | whole
    if again:
        why = "site-wide rules, over every run" if daily else "again, over every run, as their code or data changed"
        say(f"running {why}: {', '.join(sorted(again))}")
        c, p, f = cp.check(data, None, again, None, workers)
        unpassed = set(cp.unchecked(again, c, check_least=True))
        mine = lambda k: (k[1] if isinstance(k, tuple) else k) in again
        checked.update({k: v for k, v in c.items() if mine(k)})
        passed.update({k: v for k, v in p.items() if mine(k)})
        found = [*found, *(x for x in f if x["rule"] in again)]
    say(f"judged {sum(map(len, chosen.values()))} runs of {len(chosen)} players"
        + ("" if explicit is None else ", as listed"))

    # the totals: the stored counts, moved by every run that is new or changed, listed or not
    moved = {k: set(v) for k, v in changed.items()}
    for k, v in chosen.items():
        moved.setdefault(k, set()).update(v)
    contribs, agg, owned = {}, dict(before["agg"]), {}
    stored = set()
    if baseline is not None:
        stored = {n for n in (*STORED, *TALLIED) if n in cp.BY_NAME and before["hashes"].get(n) == hashes[n]}
        diff = work / "diff"
        place_scoped(index, data, diff, moved, link)
        new = contributions(index, diff, moved, stored & set(STORED), workers)
        for (pkey, ts), value in tallies(keep).items():
            new.setdefault(pkey, {}).setdefault(ts, {})["tally"] = value
        touched = []
        for pkey, runs in sorted(moved.items()):
            mine = load_contrib(folder, pkey)
            for ts in sorted(runs, key=str):
                had = mine.pop(ts, {})
                old = {k: v for k, v in had.items() if k in stored or k == "tally"}
                stale = {k: v for k, v in had.items() if k not in old}  # left for --all --rules to redo
                value = new.get(pkey, {}).get(ts, {})
                if "tally" not in value and ts not in chosen.get(pkey, ()) and "tally" in old:
                    value = {**value, "tally": old["tally"]}  # not judged this time: its tally stands
                move(agg, pkey, ts, old, -1, owned)
                move(agg, pkey, ts, value, 1, owned)
                for part in (old, value):
                    touched.append(part.get("tally", {}))
                if value or stale:
                    mine[ts] = {**stale, **value}
            contribs[pkey] = mine
        totals_file_moved = any(before["keys"].get(k) != etags.get(k) for k in TOTALS_FILES)
        recheck = before.get("recheck_totals", False)  # a total failed last time: compare it again
        if daily or moved or totals_file_moved or recheck:
            if daily or not moved or recheck:  # a recount with no run changed: every stored tally
                touched.append(agg.get("tally", {}))
            _stored_findings(data, index, agg, stored & set(STORED), checked, passed, found)
            found += _tally_findings(agg, touched, stored, checked)
    index["agg"] = agg
    files = set(etags) & {k for k, tag in etags.items() if before["keys"].get(k) != tag}
    for part in (scoped, work / "diff"):
        files |= {p.relative_to(part).as_posix() for p in part.rglob("*") if p.is_file()}
    runs = {(k, ts) for k, v in chosen.items() for ts in v}
    if again:
        files |= {p.relative_to(data).as_posix() for p in data.rglob("*") if p.is_file()}
        runs |= {(k, ts) for k, info in index["players"].items() for ts in all_runs(info)}
    return {"checked": checked, "passed": passed, "found": found, "chosen": chosen, "index": index,
            "contribs": contribs, "owned": owned, "hashes": hashes, "again": again, "unpassed": unpassed,
            "kept": failed - again, "stamp": stamp, "read": (len(runs), len(files)),
            "stale_stored": sorted({n for n in (*STORED, *TALLIED) if n in cp.BY_NAME} - stored)}


def site_wide_lines(checked, again: set, carried: set, stale: list) -> list:
    """The site-wide rules of a scoped check: those it did not check, ran again, and carried as still failing."""
    import check_published as cp
    site = set(unscoped_rules()) | {n for n in STORED if n in cp.BY_NAME}
    unchecked = ({n for n in site if not checked[n]} | set(stale)) - again - carried
    lines = [f"site-wide rules not checked: {', '.join(sorted(unchecked)) or 'none'}"]
    if again:
        lines.append(f"site-wide rules run again over every run: {', '.join(sorted(again))}")
    if carried:
        lines.append(f"site-wide rules carried as still failing: {', '.join(sorted(carried))}")
    return lines


def report_lines(result: dict, baseline, daily: bool = False) -> list:
    """What a scoped check did not look at. A daily one ran every site-wide rule."""
    seconds = (baseline or {}).get("seconds", {})
    took = lambda n: f"{seconds[n]:.1f} s in the last full check" if n in seconds else "time not measured"
    lines = [f"not run in scoped mode: {n} ({took(n)})" for n in unscoped_rules() if not daily]
    command = "python tools/daily_data_check.py --all"
    if baseline is not None:
        command += f" --rules {' '.join(result['stale_stored'])}"
    for name in result["stale_stored"]:
        lines.append(f"not checked: {name}, totals over all runs: {why_stale(name, baseline)} ({took(name)}). "
                     f"To check: {command}")
    if baseline is not None:
        moved = sorted(n for n, h in result["hashes"].items() if baseline["hashes"].get(n) != h)
        if moved:
            lines.append(f"rules changed since older runs were checked, and older runs have not been checked by "
                         f"them: {', '.join(moved)}")
            lines.append(f"to check them: python tools/daily_data_check.py --all --rules {' '.join(moved)}")
    return lines
