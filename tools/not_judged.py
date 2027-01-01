"""A mistake can hide by making rows "not judged": they are no failures. The daily check keeps, per per-run
rule, how many runs it judged and how many it could not, and fails when the not-judged share jumps.

A rule's share is not judged / (judged + not judged). A run not judged only for want of an event log (uploaded
without the mod) is in neither count, so a rule that needs logs is measured on logged runs. It jumps when it is more than JUMP above the stored share,
or when the judged share is under KEPT of the stored judged share, over at least MIN_ROWS runs. Smaller batches (a daily check judges a few runs) add up until they reach MIN_ROWS.
A jump stays failing until a check of the rule over every run is back within the limit, or an entry in
tools/not_judged_exceptions.json allows it: {"rule": name, "share": highest share allowed, "reason": why}.
The stored share is set and replaced only by a check of the rule over every run that is within the limit."""
import json
from pathlib import Path

JUMP = 0.20
KEPT = 0.5
MIN_ROWS = 20
NO_LOG = "no event log to compare with"  # the NotJudged reason in check_published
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
    reasons = {}
    for f in found:
        if f.get("unjudged") and f["ts"] is not None:
            reasons.setdefault((f["rule"], f["run"], f["ts"]), set()).add(f["unjudged"])
    unjudged = {}
    for (rule, *item), whys in reasons.items():
        if whys != {NO_LOG}:
            unjudged.setdefault(rule, set()).add(tuple(item))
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
        if base is not None and _share(mine) > allowed.get(name, 0.0) and (
                _share(mine) > _share(base) + JUMP or 1 - _share(mine) < (1 - _share(base)) * KEPT):
            if name in full or name not in jumps:  # a batch never replaces what is already failing
                jumps[name] = {"was": base, "now": mine, "date": date}
            continue
        if name in full:
            jumps.pop(name, None)
            shares[name] = mine
    for name in list(jumps):  # an exception written since
        if _share(jumps[name]["now"]) <= allowed.get(name, -1.0):
            shares[name] = jumps.pop(name)["now"]
    out = {"shares": shares, "share_window": window, "share_jumps": jumps}
    if stored.get("shares_complete"):  # written by a complete check of every rule over every run
        out["shares_complete"] = True
    return out


def lines(jumps: dict) -> list:
    return [f"not judged jumped, {name}: {_share(j['was']):.0%} to {_share(j['now']):.0%} of {sum(j['now'])} runs "
            f"({j['date']}); fix it, or write an entry in tools/not_judged_exceptions.json"
            for name, j in sorted(jumps.items())]
