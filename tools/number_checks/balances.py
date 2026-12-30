"""Per-run rules on the run file's own running totals: gold, HP and max HP on each floor must follow from
the floor before and what the floor's record says changed.

Every seat is judged. The uploader's own mismatch fails unless balance_exceptions.json lists that exact
row (floor, field and difference). A teammate's mismatch is not judged: the file is the uploader's
machine's view of a teammate. For gold that is shown by teammates' own uploads of such floors, which
balance; for HP it is assumed, not proven.
"""
import hashlib
import json
import re
from pathlib import Path

from number_checks.base import Rule
from number_checks.run_file import _NEEDS, floors, seat_stats

EXCEPTIONS = Path(__file__).with_name("balance_exceptions.json")
TEAMMATE = ("the run file is the uploader's machine's view of a teammate, which can miss gold spent or "
            "health changes")
ROWS, USED = "balance rows judged", "balance exception used"
FIELD = re.compile(r"slot (\d+) floor (\d+) (\w+)")


def load(path=EXCEPTIONS):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def run_key(doc):
    return hashlib.sha256(f"{doc.get('seed')}|{doc.get('start_time')}".encode()).hexdigest()[:16]


def num(s, key):
    return s.get(key) or 0


# Each takes (the floor before, this floor, whether it is the run's last) and returns what the floor
# should hold where it holds something else that nothing explains, else None.

def gold(prev, s, last):
    want = (num(prev, "current_gold") + num(s, "gold_gained") - num(s, "gold_spent") - num(s, "gold_lost")
            - num(s, "gold_stolen"))
    cur = num(s, "current_gold")
    clamped = want < 0 and 0 <= cur <= num(s, "gold_gained")  # a loss stops at 0 (PlayerCmd.LoseGold)
    dead = cur == 0 and num(s, "current_hp") == 0
    return None if cur == want or clamped or dead else want


def hp(prev, s, last):
    want = num(prev, "current_hp") - num(s, "damage_taken") + num(s, "hp_healed")
    cur = num(s, "current_hp")
    clamped = cur == 0 and want < 0
    killed = cur == 0 and last
    capped = cur == num(s, "max_hp") and want > cur
    return None if cur == want or clamped or killed or capped else want


def max_hp(prev, s, last):
    want = num(prev, "max_hp") + num(s, "max_hp_gained") - num(s, "max_hp_lost")
    cur = num(s, "max_hp")
    dead = cur == 0 and num(s, "current_hp") == 0
    return None if cur == want or dead else want


GOLD = (("gold", "current_gold", gold),)
HEALTH = (("hp", "current_hp", hp), ("max_hp", "max_hp", max_hp))


def balance(run, name, figures):
    """(rows judged, failures, one not-judged entry per row) of every seat's floors after its first."""
    n, bad, unjudged = 0, [], []
    all_floors = floors(run)
    for seat in range(len(run.doc.get("players") or [])):
        stats = seat_stats(run, seat)
        for floor, prev, s in zip(all_floors[1:], stats, stats[1:]):
            if prev is None or s is None:
                continue
            for field, source, rule in figures:
                want = rule(prev, s, floor.index == len(all_floors) - 1)
                if want is not None and seat != run.seat:
                    unjudged.append(TEAMMATE)
                    continue
                n += 1
                if want is not None:
                    bad.append((f"slot {seat} floor {floor.index} {field}", num(s, source), want))
    run.tally[ROWS, name] += n
    return n, bad, unjudged


def rule_gold_balance(run):
    return balance(run, "gold_balance", GOLD)


def rule_hp_balance(run):
    return balance(run, "hp_balance", HEALTH)


def entry_id(entry):
    return entry["key"], entry["floor"], entry["field"], entry["diff"]


def exceptions_of(entries, figures):
    """The framework's (reason, predicate) pairs for the listed rows of these figures. A row is excused
    only by an entry with its run, floor, field and difference."""
    fields = {f[0] for f in figures}
    reasons = {}
    for e in entries:
        if e["field"] in fields:
            reasons.setdefault(e["reason"], set()).add(entry_id(e))

    def proven(listed):
        def test(run, field, published, expected):
            seat, floor, what = FIELD.fullmatch(field).groups()
            row = (run_key(run.doc), int(floor), what, published - expected)
            if int(seat) != run.seat or row not in listed:
                return False
            run.tally[(USED, *row)] += 1
            return True
        return test

    return tuple((reason, proven(listed)) for reason, listed in sorted(reasons.items()))


def report_lines(rule_names, checked, full):
    """Rows judged by each rule that ran and, on full data, the listed rows that matched nothing."""
    mine = {r.name: r for r in RULES if r.name in rule_names}
    lines = [f"rows judged, {name}: {checked[ROWS, name]}" for name in mine]
    if full:
        fields = {f[0] for name in mine for f in FIGURES[name]}
        lines += [f"stale entry in balance_exceptions.json, matches no row: {e['key']} floor {e['floor']} "
                  f"{e['field']} {e['diff']:+}"
                  for e in load() if e["field"] in fields and not checked[(USED, *entry_id(e))]]
    return lines


FIGURES = {"gold_balance": GOLD, "hp_balance": HEALTH}
RULES = [
    Rule("gold_balance", "timeline[] gold, goldGained", "the floor before and the floor's gold changes",
         rule_gold_balance, needs=_NEEDS, least=20000, exceptions=exceptions_of(load(), GOLD)),
    Rule("hp_balance", "timeline[] hpAfter, maxHp", "the floor before and the floor's HP changes",
         rule_hp_balance, needs=_NEEDS, least=20000, exceptions=exceptions_of(load(), HEALTH)),
]
