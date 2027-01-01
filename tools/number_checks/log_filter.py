"""The checks' own reading of which raw log events count, kept apart from the site's filter so that a
mistake in the site's is seen.

A log is the mod's events in `q` order. A fight starts at `fight0` (a.enc, a.attempt, fight tag `f`),
ends at `fight1`, and what follows up to the next `fight0` belongs to its floor. The game saves on
entering a room, so a fight quit partway starts again from the beginning. A fight is dropped only when
it was restarted or replayed:
- a `restart` event names its tag and attempt number;
- the next `fight0` is the same encounter with the attempt number after its own;
- it has no `fight1` and a later fight was started (no run moves on from an unfinished fight).
An event tagged for another fight than the one it sits in was written late: its fight was already over
(or dropped), so it happened in neither this fight nor on this floor, and is left out.
Every other event is kept. `restart` is a marker, not something that happened in a fight."""


def _args(e):
    return e["a"] if isinstance(e.get("a"), dict) else {}


def _attempt(e):
    n = _args(e).get("attempt")
    return n if type(n) is int and n > 0 else 1


def _ordered(events):
    return sorted((e for e in events if isinstance(e, dict)), key=lambda e: e.get("q", 0))


def _split(events):
    """(events before the first fight, [each fight's events up to the next fight0])."""
    before, fights = [], []
    for e in events:
        if e.get("k") == "fight0":
            fights.append([e])
        else:
            (fights[-1] if fights else before).append(e)
    return before, fights


def _dropped(events):
    """(ordinals of the fights restarted or replayed, those of them the mod's attempt count saw)."""
    _, fights = _split(events)
    counted = set()
    for e in events:
        if e.get("k") != "restart":
            continue
        for i in reversed(range(len(fights))):
            start = fights[i][0]
            if (start.get("q", 0) < e.get("q", 0) and start.get("f") == e.get("f")
                    and _attempt(start) == _args(e).get("attempt")):
                counted.add(i)
                break
    for i in range(1, len(fights)):
        old, new = fights[i - 1][0], fights[i][0]
        if _args(old).get("enc") == _args(new).get("enc") and _attempt(new) == _attempt(old) + 1:
            counted.add(i - 1)
    unfinished = {i for i, fight in enumerate(fights[:-1]) if not any(e.get("k") == "fight1" for e in fight)}
    return counted | unfinished, counted


def kept_events(events):
    """The events anything public may be counted from. The fight tag of each later event is lowered by
    the replays the mod counted before it, so a run reads as if it had none."""
    events = _ordered(events)
    dropped, counted = _dropped(events)
    out, fights = _split(events)
    shift = 0
    for i, fight in enumerate(fights):
        if i in dropped:
            shift += i in counted
            continue
        tag = fight[0].get("f")
        for e in fight:
            if e is not fight[0] and type(tag) is int and type(e.get("f")) is int and e["f"] != tag:
                continue  # written late by another fight
            out.append({**e, "f": e["f"] - shift} if shift and type(e.get("f")) is int else e)
    return [e for e in out if e.get("k") != "restart"]


def unreliable(events, log_health):
    """The `q` of each fight0 whose numbers the mod itself says have holes: the fight holds an `err`
    event, or logHealth lists it (`incompleteFights`, 0-based over every fight0 of the log)."""
    _, fights = _split(_ordered(events))
    listed = log_health.get("incompleteFights") if isinstance(log_health, dict) else None
    listed = set(i for i in listed if type(i) is int) if isinstance(listed, list) else set()
    return {fight[0].get("q") for i, fight in enumerate(fights)
            if i in listed or any(e.get("k") == "err" for e in fight)}
