"""Rows a rule cannot judge that pass the unjudged ceilings, because a condition holds for that very row.

A count can grow to cover a real gap; a condition is asked of each row, so a run that has a log, or the
uploader's own row, can never fall under it. A row the condition does not hold for is held to its ceiling in
tools/release_data_check_accepted.json like any other (none is written for these reasons, so it fails).
tools/prove_unjudged.py proves the same conditions row by row by its own reading of the data."""
ROUNDING = 16  # two ids this close can be the same double at the size of a Steam ID
CLASH = "two players of the run have ids within rounding of each other"
STORED_LOGS = "stored_logs.json"  # in a downloaded data folder: {account: [start times]} of telemetry/
NO_LOG = "the run has no log"
NO_EVENT_LOG = "no event log to compare with"
NO_SEATS = "no seats"
TEAMMATE = ("the run file is the uploader's machine's view of a teammate, which can miss gold spent or "
            "health changes")


class Row(str):
    """A not-judged reason that says which seat's row it is about."""

    def __new__(cls, text, seat, floor, field):
        out = super().__new__(cls, text)
        out.seat, out.floor, out.field = seat, floor, field
        return out

    def __getnewargs__(self):
        return str(self), self.seat, self.floor, self.field


def clash(run) -> bool:
    """Two players of the run have ids too close to tell apart, so no row of it can be excepted."""
    ids = []
    for p in run.doc.get("players") or []:
        try:
            ids.append(int(p.get("id")))
        except (TypeError, ValueError, OverflowError):
            pass
    ids.sort()
    return any(b - a <= ROUNDING for a, b in zip(ids, ids[1:]))


def _no_log(run, why, stored):
    """No uploaded copy holds a log and none is stored under telemetry/. `stored` None: not listed, so
    not proven."""
    return (run.log is None and run.raw_log is None and not run.other_logs
            and stored is not None and run.pub.get("ts") not in stored)


def _no_seats(run, why, stored):
    """A multiplayer run with a log, of which no event of any uploaded copy names a seat."""
    logs = [run.raw_log, *(log for _, log in run.other_logs)]
    return (len(run.doc.get("players") or []) > 1 and run.raw_log is not None
            and not any(a.get("sourceSlot") is not None or a.get("targetSlot") is not None
                        for log in logs for e in log if isinstance(e, dict) for a in [e.get("a") or {}]))


def _teammate(run, why, stored):
    """The run file names the uploader at exactly one of several seats, and the row is another's."""
    seat = getattr(why, "seat", None)
    players = run.doc.get("players") or []
    mine = [i for i, p in enumerate(players) if _names(p.get("id"), run.account)]
    return len(players) > 1 and len(mine) == 1 and type(seat) is int and seat != mine[0]


def _names(player_id, account):
    try:
        return str(player_id) == account or float(player_id) == float(account)
    except (TypeError, ValueError):
        return False


CONDITIONS = {
    ("log_fight_turns", NO_LOG): _no_log,
    ("damage_leader", NO_EVENT_LOG): _no_log,
    ("damage_leader", NO_SEATS): _no_seats,
    ("gold_balance", TEAMMATE): _teammate,
    ("hp_balance", TEAMMATE): _teammate,
}


def holds(rule: str, why: str, run, stored) -> bool:
    """Whether this not-judged row of `run` is excepted. `stored`: the start times of the account's stored
    logs, None when they were not listed."""
    condition = CONDITIONS.get((rule, str(why)))
    return bool(condition and not clash(run) and condition(run, why, stored))
