"""A mistake can hide by making rows "not judged": they are no failures. The daily check keeps, per per-run
rule, how many runs it judged and how many it could not, and fails when the not-judged share jumps.

A rule's share is not judged / (judged + not judged). It jumps when it is more than JUMP above the stored share,
over at least MIN_ROWS runs. Smaller batches (a daily check judges a few runs) add up until they reach MIN_ROWS.
A jump stays failing until a full check (--all) is back within the limit, or an entry in
tools/not_judged_exceptions.json allows it: {"rule": name, "share": highest share allowed, "reason": why}.
The stored share is replaced by a full check within the limit; a jump never replaces it."""
import json
from pathlib import Path

JUMP = 0.20
MIN_ROWS = 20
EXCEPTIONS = Path(__file__).resolve().parent / "not_judged_exceptions.json"


def load_exceptions(path=None) -> dict:
    """{rule: highest share allowed}. An entry without a reason is refused."""
    out = {}
    for e in json.loads(Path(path or EXCEPTIONS).read_text(encoding="utf-8"))["accepted"]:
        if not str(e.get("reason", "")).strip():
            raise ValueError(f"not-judged exception for {e.get('rule')} has no reason")
        out[e["rule"]] = float(e["share"])
    return out


def counts(rules, checked, found) -> dict:
    """{rule: [runs judged, runs not judged]} of those of `rules` that looked at any run."""
    unjudged = {}
    for f in found:
        if f.get("unjudged") and f["ts"] is not None:
            unjudged.setdefault(f["rule"], set()).add((f["run"], f["ts"]))
    out = {n: [checked[n], len(unjudged.get(n, ()))] for n in rules}
    return {n: c for n, c in out.items() if sum(c)}


def _share(c) -> float:
    return c[1] / sum(c)


def compare(stored: dict, now: dict, full: set, allowed: dict, date: str) -> dict:
    """The new {"shares", "share_window", "share_jumps"}. `now` is this check's counts(); `full` names the rules
    that ran over every run, whose counts stand alone."""
    shares = dict(stored.get("shares", {}))
    window = dict(stored.get("share_window", {}))
    jumps = dict(stored.get("share_jumps", {}))
    for name, mine in now.items():
        if name not in full:
            held = window.get(name, [0, 0])
            mine = [held[0] + mine[0], held[1] + mine[1]]
        if sum(mine) < MIN_ROWS:
            if name not in full:
                window[name] = mine
            continue
        window.pop(name, None)
        base = shares.get(name)
        if base is not None and _share(mine) > max(_share(base) + JUMP, allowed.get(name, 0.0)):
            jumps[name] = {"was": base, "now": mine, "date": date}
            continue
        jumps.pop(name, None)
        if name in full or base is None:
            shares[name] = mine
    for name in list(jumps):  # an exception written since
        if _share(jumps[name]["now"]) <= allowed.get(name, -1.0):
            shares[name] = jumps.pop(name)["now"]
    return {"shares": shares, "share_window": window, "share_jumps": jumps}


def lines(jumps: dict) -> list:
    return [f"not judged jumped, {name}: {_share(j['was']):.0%} to {_share(j['now']):.0%} of {sum(j['now'])} runs "
            f"({j['date']}); fix it, or write an entry in tools/not_judged_exceptions.json"
            for name, j in sorted(jumps.items())]
