"""What a rule is, and what it may say instead of a pass or a failure."""
from dataclasses import dataclass, field
from pathlib import Path


class NotJudged(Exception):
    """The source cannot prove this figure either way."""


class Skipped(Exception):
    """A rule could not run at all, for the reason given: returned or raised, neither a pass nor a failure."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = str(reason)


class Rows(str):
    """A not-judged reason that stands for `rows` rows."""

    def __new__(cls, text, rows):
        out = super().__new__(cls, text)
        out.rows = rows
        return out

    def __getnewargs__(self):
        return str(self), self.rows


COMPARED = "compared"  # key of run.counts and of check's counts: (COMPARED, rule name, what)


def differs(field, published, expected):
    return [] if published == expected else [(field, published, expected)]


@dataclass(frozen=True)
class Rule:
    name: str
    field: str   # the published field it ends at
    truth: str   # where the expected value comes from
    fn: object = None  # per run; None for completeness, site_totals and whole-site rules
    exceptions: tuple = ()  # (reason, predicate(run, field, published, expected)); run is None for whole-site rows
    # (reason, predicate) as above, for a traced mistake on the site that is still to be fixed. The predicate
    # proves the row is that mistake: it reproduces the published value or checks the exact condition.
    faults: tuple = ()
    log: bool = False  # needs the event log
    partial: object = None  # whole-site: partial(player) -> small picklable value, in the worker
    finish: object = None  # whole-site: finish(data, {slug: value}) -> (n, bad, unjudged), once
    needs: tuple = ()  # repo paths or globs the number depends on
    least: int = 0  # fewest items the rule must have looked at on full data
    relies: tuple = ()  # rule names: a pass here counts only when each of these passed in full
    # (what, label, fewest on full data) of counts the rule adds under COMPARED, for a rule whose `checked` is
    # only its fully judged runs
    compared: tuple = ()


@dataclass
class Player:
    """What a whole-site rule's partial gets: one player, from what the check has already read."""
    slug: str
    account: str  # None for a profile with no uploads; private, never printed or returned
    name: str
    data: Path
    pubs: dict = field(default_factory=dict)  # {ts: published run}
    docs: dict = field(default_factory=dict)  # {ts: the kept publishable run file}
    seats: dict = field(default_factory=dict)  # {ts: the uploader's seat, or None}
    copies: dict = field(default_factory=dict)  # {ts: every uploaded copy}
    runs: dict = field(default_factory=dict)  # {ts: Run}
