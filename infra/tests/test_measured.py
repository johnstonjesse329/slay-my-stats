"""The ingest Lambda's per-floor numbers against the ones the owner's local export makes.

    infra\\.venv\\Scripts\\python.exe -m unittest discover infra/tests

infra/lambda/ingest/measured.py is a second copy of what tools/power_curve/export_measured.py
does for logs on this machine, and these hold the two together on real logs: same floors,
same numbers, field by field. They need the logs and runs under tools/power_curve (kept out
of the repo) and the game's card data, and are skipped without them.
"""
import gzip
import inspect
import json
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO), str(REPO / "infra" / "lambda" / "ingest"), str(REPO / "tools"),
                str(REPO / "tools" / "power_curve")]

import handler  # noqa: E402
import measured  # noqa: E402
import run  # noqa: E402

TEST_BUILD = "v0.114.0"   # a build with a snapshot: most tests here are not about the build
_measured = measured.measured


def _measured_on_a_known_build(log, timeline, *, run=None, build=None, **kw):
    return _measured(log, timeline, run=run, build=build or (run or {}).get("build") or TEST_BUILD, **kw)


measured.measured = _measured_on_a_known_build


class WrapperKeepsUp(unittest.TestCase):
    """handler swallows the TypeError a missing keyword raises, so a wrapper that falls behind
    the real function only shows up as runs with no numbers."""

    def test_the_wrapper_accepts_every_parameter_of_the_real_function(self):
        args, kwargs = [], {}
        for name, p in inspect.signature(_measured).parameters.items():
            if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD):
                args.append(None)
            elif p.kind == p.KEYWORD_ONLY:
                kwargs[name] = None
        inspect.signature(_measured_on_a_known_build).bind(*args, **kwargs)


class FixtureBuildHasData(unittest.TestCase):
    """TEST_BUILD must resolve to game data. game_builds/ is gitignored: a worktree without it makes every
    fixture an unknown_build and fails other tests with confusing key diffs, so fail here, plainly."""

    def test_test_build_resolves(self):
        self.assertEqual(measured.card_table(TEST_BUILD)[1], "exact",
                         "no game data for TEST_BUILD: copy game_builds/ into this checkout")

LOGS = REPO / "tools" / "power_curve" / "telemetry_raw"
RAW = REPO / "tools" / "power_curve" / "gamma_raw"
CARDS = REPO / "card_data.json"


def _local():
    """[(steam id, ts, raw log, raw run)] for every v3 log that has its run file beside it."""
    if not (LOGS.exists() and RAW.exists() and CARDS.exists()):
        return []
    import telemetry_report as tr
    runs = tr.load_runs()
    out = []
    for f in sorted(LOGS.rglob("*.json.gz")):
        with gzip.open(f, "rt", encoding="utf-8") as fh:
            log = json.load(fh)
        key = (f.parent.name, int(f.name.split(".")[0]))
        if isinstance(log, dict) and log.get("v") == 3 and key in runs:
            out.append((*key, log, runs[key]))
    return out


LOCAL = _local()


class ResourceGains(unittest.TestCase):
    def sample(self, items, parsed, *, repeat_event=None):
        enc = "ENCOUNTER.TEST_SUBJECT"
        events = [("fight0", {"enc": enc}), *items]
        log = {"v": 3, "log": [{"q": q, "f": 0, "t": 1, "k": k, "a": a}
                               for q, (k, a) in enumerate(events)]}
        if repeat_event is not None:
            log["log"].insert(repeat_event + 1, log["log"][repeat_event].copy())
        (row,) = measured.measured(log, [{"floor": 1, "turns": 1, "enc": enc}], run=parsed)
        return row

    def test_solo_energy_counts_the_energy_each_turn_started_with(self):
        close = ("fight1", {})
        row = self.sample([("turn0", {"energy": 3, "turn": 1}),
                           ("turn0", {"energy": 3, "turn": 2}), ("action0", {}), close],
                          {"char": "IRONCLAD"})
        self.assertEqual((row["gained"], row["resourceTurns"]), (6, 2))
        # Anything granted during a turn comes on top of what it started with.
        row = self.sample([("turn0", {"energy": 3, "turn": 1}), ("energy+", {"n": 2}), close],
                          {"char": "IRONCLAD"})
        self.assertEqual(row["gained"], 5)
        # Turns that record no energy keep the old, bonus-only reading.
        row = self.sample([("turn0", {"turn": 1}), ("energy+", {"n": 2}), close], {"char": "IRONCLAD"})
        self.assertEqual(row["gained"], 2)

    def test_only_positive_star_gains_count_for_solo_regent(self):
        start = ("turn0", {"energy": 3, "turn": 1})
        close = ("fight1", {})
        gains = [("star", {"n": 4}), ("star", {"n": -2}), ("energy+", {"n": 2})]
        row = self.sample([start, *gains, close], {"char": "REGENT"})
        self.assertEqual((row["gained"], row["stars"], row["resourceTurns"]), (5, 4, 1))
        # A measured zero is kept, not dropped: the turn recorded starting with none.
        row = self.sample([("turn0", {"energy": 0, "turn": 1}), ("action0", {}), close], {"char": "REGENT"})
        self.assertEqual((row["gained"], row["stars"]), (0, 0))
        row = self.sample([start, close], {"char": "IRONCLAD"})
        self.assertNotIn("stars", row)
        self.assertNotIn("gained", row)
        self.assertNotIn("stars", self.sample([start, *gains], {"char": "REGENT"}))

    def test_energy_uses_recipient_and_observed_turns_in_coop(self):
        a = {"mp": True, "party": ["REGENT", "REGENT", "IRONCLAD"]}
        starts = [("turn0", {"targetSlot": slot, "turn": turn, "energy": 3})
                  for slot, turn in [(0, 1), (1, 1), (1, 2)]]
        gains = [("energy+", {"sourceSlot": 0, "targetSlot": 1, "n": 5}), ("star", {"n": 2})]
        row = self.sample([*starts, *gains, ("fight1", {})], a)
        self.assertEqual(row["resourcesBySlot"], [
            {"gained": 3, "resourceTurns": 1}, {"gained": 11, "resourceTurns": 2}, None,
        ])
        self.assertNotIn("stars", row)
        row = self.sample([*starts, *gains, ("energy+", {"n": 9}), ("fight1", {})], a)
        self.assertNotIn("resourcesBySlot", row)

    def test_energy_counts_extra_turns_and_ignores_duplicate_turn_events(self):
        row = self.sample([
            ("turn0", {"targetSlot": 0, "turn": 1, "energy": 3}),
            ("turn0", {"targetSlot": 1, "turn": 1, "energy": 3}),
            ("extra", {"turn": 1, "energy": 3}),
            ("turn0", {"targetSlot": 1, "turn": 1, "energy": 3}),
            ("energy+", {"targetSlot": 1, "n": 6}),
            ("fight1", {}),
        ], {"mp": True, "party": ["IRONCLAD", "REGENT"]}, repeat_event=4)
        self.assertEqual(row["resourcesBySlot"], [
            {"gained": 3, "resourceTurns": 1}, {"gained": 12, "resourceTurns": 2},
        ])


    def test_a_gain_before_the_turn_opens_is_not_counted_twice(self):
        early = [("energy+", {"targetSlot": 0, "n": 2}), ("turn0", {"targetSlot": 0, "turn": 1, "energy": 5}),
                 ("energy+", {"targetSlot": 0, "n": 1}), ("side1", {"side": "Player"}),
                 ("energy+", {"targetSlot": 0, "n": 4}), ("fight1", {})]
        self.assertEqual(self.sample(early, {"char": "IRONCLAD"})["gained"], 6)
        both = [("turn0", {"targetSlot": 1, "turn": 1, "energy": 3}), *early]
        row = self.sample(both, {"mp": True, "party": ["IRONCLAD", "REGENT"]})
        self.assertEqual([r["gained"] for r in row["resourcesBySlot"]], [6, 3])


class PartyDamage(unittest.TestCase):
    def test_resume_uses_completed_retry_and_keeps_repeated_floors(self):
        enc = "ENCOUNTER.TEST_SUBJECT"
        events = []
        for attempt, (damage, closed) in enumerate(((141, False), (1560, True), (200, True), (30, False))):
            args = [
                ("fight0", {"enc": enc, "damageSlots": 2}),
                ("turn0", {}),
                ("hp", {"c": "enemy", "enemy": True, "d": -damage}),
                ("hit", {"by": "P", "t": "enemy", "sourceSlot": 0, "enemy": True, "unb": damage - 1}),
                ("hit", {"by": "P", "t": "enemy", "sourceSlot": 1, "enemy": True, "unb": 1}),
            ]
            if closed:
                args.append(("fight1", {}))
            events.extend({"k": kind, "a": data, "t": 1, "f": attempt} for kind, data in args)

        nodes = [{"floor": floor, "turns": 1, "fight": enc} for floor in (44, 47, 50)]
        log = handler.clean_event_log({"v": 3, "log": events})
        rows = measured.measured(log, nodes)
        self.assertEqual([(r["floor"], r["removed"], r.get("damageBySlot")) for r in rows], [
            (45, 1560, [1559, 1]), (48, 200, [199, 1]), (51, 30, None),
        ])

    def test_incoming_damage_requires_reconciled_player_slots(self):
        # Both players are named P, including when one player hits the other.
        # The lethal hit has no recv, while the blocked hit appears in both hooks.
        blocked = {"t": "P", "targetSlot": 0, "blk": 15, "unb": 0}
        lethal = {"by": "P", "sourceSlot": 0, "t": "P", "targetSlot": 1,
                  "blk": 3, "unb": 8, "ovk": 5}
        combat = [("hit", blocked), ("recv", blocked), ("hit", lethal),
                  ("hp", {"c": "P", "targetSlot": 1, "d": -8})]
        cases = [
            ("attributed", 2, combat, True, [{"blocked": 15, "taken": 0}, {"blocked": 3, "taken": 8}]),
            ("legacy", None, combat, True, None),
            ("unassigned", 2, combat + [("hit", {"t": "P", "blk": 1, "unb": 0})], True, None),
            ("missing_hit", 2, combat[1:], True, None),
            ("mismatched", 2, combat + [("hp", {"c": "P", "targetSlot": 0, "d": -2})], True, None),
            ("incomplete", 2, combat, False, None),
        ]
        for name, slots, events, closed, expected in cases:
            with self.subTest(name=name):
                events = [("fight0", {"enc": "ENCOUNTER.TOAD", "damageSlots": slots}),
                          ("turn0", {}), *events]
                if closed:
                    events.append(("fight1", {}))
                log = {"v": 3, "log": [{"k": kind, "a": args, "t": 1} for kind, args in events]}
                nodes = [{"floor": 25, "turns": 1, "enc": "ENCOUNTER.TOAD"}]
                rows = measured.measured(handler.clean_event_log(log), nodes)
                self.assertEqual(rows[0].get("incomingBySlot"), expected)

    def test_only_completed_fights_with_player_attribution_have_party_damage(self):
        def events(encounter, slots, closed=True):
            args = {"enc": encounter}
            if slots:
                args["damageSlots"] = slots
            events = [
                ("fight0", args),
                ("hit", {"by": "P", "t": "enemy", "sourceSlot": 0, "enemy": True, "unb": 11, "ovk": 50}),
                ("hit", {"by": "P", "t": "enemy", "sourceSlot": 1, "enemy": True, "unb": 7}),
                ("hit", {"t": "enemy", "enemy": True, "unb": 99}),
                ("hit", {"by": "P", "t": "pet", "sourceSlot": 0, "enemy": False, "unb": 99}),
            ]
            if closed:
                events.append(("fight1", {}))
            return events

        fights = [events("ENCOUNTER.NEW", 3), events("ENCOUNTER.OLD", None),
                  events("ENCOUNTER.PARTIAL", 3, closed=False)]
        log = {"v": 3, "log": [{"k": kind, "a": args, "t": 1}
                               for fight in fights for kind, args in fight]}
        nodes = [{"floor": i, "turns": 1, "enc": enc} for i, enc in enumerate(
            ("ENCOUNTER.NEW", "ENCOUNTER.OLD", "ENCOUNTER.PARTIAL"))]
        rows = measured.measured(log, nodes)
        self.assertEqual([r.get("damageBySlot") for r in rows], [[11, 7, 0], None, None])


    def test_damage_with_no_dealer_reaches_the_seat_whose_stack_dealt_it(self):
        def pow_(slot, d, n):
            return ("pow", {"c": "enemy", "targetId": 1, "p": "POWER.POISON_POWER", "d": d, "n": n,
                            **({} if slot is None else {"sourceSlot": slot})})

        events = [("fight0", {"enc": "ENCOUNTER.TOAD", "damageSlots": 2}), ("turn0", {}),
                  ("hp", {"c": "enemy", "targetId": 1, "d": -5, "hp": 40}),
                  ("hit", {"by": "P", "t": "enemy", "targetId": 1, "sourceSlot": 0, "enemy": True, "unb": 5}),
                  pow_(0, 6, 6), pow_(1, 4, 10), ("side0", {"side": "Enemy"}),
                  ("hp", {"c": "enemy", "targetId": 1, "d": -10, "hp": 30}),
                  ("hit", {"by": "", "t": "enemy", "targetId": 1, "enemy": True, "unb": 10}),
                  pow_(None, -1, 9), ("fight1", {})]
        log = handler.clean_event_log({"v": 3, "log": [{"k": k, "a": a, "t": 1, "f": 0} for k, a in events]})
        rows = measured.measured(log, [{"floor": 3, "turns": 1, "enc": "ENCOUNTER.TOAD"}])
        self.assertEqual((rows[0]["damageBySlot"], rows[0]["removed"]), ([11, 4], 15))

    def _last_fight(self, tail):
        """A closed first fight, then a second whose log ends with `tail`."""
        enc = "ENCOUNTER.TEST_SUBJECT"
        fights = [
            [("fight0", {"enc": enc, "damageSlots": 2}), ("turn0", {}),
             ("hp", {"c": "enemy", "enemy": True, "d": -20}),
             ("hit", {"by": "P", "t": "enemy", "sourceSlot": 0, "enemy": True, "unb": 12}),
             ("hit", {"by": "P", "t": "enemy", "sourceSlot": 1, "enemy": True, "unb": 8}),
             ("fight1", {})],
            [("fight0", {"enc": enc, "damageSlots": 2}), ("turn0", {}),
             ("hp", {"c": "enemy", "enemy": True, "d": -60}),
             ("hit", {"by": "P", "t": "enemy", "sourceSlot": 0, "enemy": True, "unb": 30}),
             ("hit", {"by": "P", "t": "enemy", "sourceSlot": 1, "enemy": True, "unb": 20}),
             ("hit", {"by": "Osty", "t": "enemy", "enemy": True, "unb": 10}), *tail],
        ]
        events = [{"k": k, "a": a, "t": 1, "f": i} for i, f in enumerate(fights) for k, a in f]
        nodes = [{"floor": floor, "turns": 1, "fight": enc} for floor in (1, 2)]
        return measured.measured(handler.clean_event_log({"v": 3, "log": events}), nodes)

    def test_a_fight_the_whole_party_died_in_publishes_its_split(self):
        rows = self._last_fight([
            ("hp", {"c": "P", "targetSlot": 1, "d": -5, "hp": 0}), ("die", {"c": "P", "stop": False}),
            ("hp", {"c": "P", "targetSlot": 0, "d": -9, "hp": 0}), ("die", {"c": "P", "stop": False}),
        ])
        self.assertEqual(rows[0]["damageBySlot"], [12, 8])
        # Pet damage with no owner slot is nobody's; the split stays under `removed`.
        self.assertEqual(rows[1]["damageBySlot"], [30, 20])
        self.assertLessEqual(sum(rows[1]["damageBySlot"]), rows[1]["removed"])

    def test_a_fight_cut_off_with_a_player_alive_has_no_split(self):
        rows = self._last_fight([
            ("hp", {"c": "P", "targetSlot": 1, "d": -5, "hp": 0}), ("die", {"c": "P", "stop": False}),
            ("hp", {"c": "P", "targetSlot": 0, "d": -9, "hp": 4}),
        ])
        self.assertEqual(rows[0]["damageBySlot"], [12, 8])
        self.assertNotIn("damageBySlot", rows[1])

    def test_a_revived_player_means_the_party_did_not_fall(self):
        rows = self._last_fight([
            ("hp", {"c": "P", "targetSlot": 1, "d": -5, "hp": 0}), ("die", {"c": "P", "stop": False}),
            ("hp", {"c": "P", "targetSlot": 0, "d": -9, "hp": 0}), ("die", {"c": "P", "stop": False}),
            ("hp", {"c": "P", "targetSlot": 0, "d": 20, "hp": 20}),
        ])
        self.assertNotIn("damageBySlot", rows[1])


def _tick(n, hp):
    """A Poison tick as the log writes it: the HP, a hit with no dealer, its receipt, then Poison -1."""
    hit = {"by": "", "t": "toad", "targetId": 4, "enemy": True, "total": n, "unb": n, "blk": 0, "ovk": 0}
    return [("hp", {"c": "toad", "targetId": 4, "d": -n, "hp": hp}), ("hit", hit), ("recv", hit),
            ("pow", {"c": "toad", "targetId": 4, "p": "POWER.POISON_POWER", "d": -1, "n": n - 1})]


def _gain(power, seat, d, n):
    return ("pow", {"c": "toad", "targetId": 4, "p": power, "d": d, "n": n, "sourceSlot": seat})


class CardsWithOddDamage(unittest.TestCase):
    @staticmethod
    def peaks(*items):
        import records
        items = [("fight0", {"enc": "ENCOUNTER.TOAD", "damageSlots": 2}),
                 ("turn0", {"targetSlot": 0, "turn": 1}), ("turn0", {"targetSlot": 1, "turn": 1}),
                 *items, ("fight1", {})]
        log = {"v": 3, "log": [{"q": q, "f": 0, "t": 1, "k": k, "a": a} for q, (k, a) in enumerate(items)]}
        got = [records.records(log, seat)["damageInTurn"] for seat in (0, 1)]
        return [row and (row["turn"], row["n"], row["parts"]) for row in got]

    def test_accelerant_ticks_each_count_once_split_by_stack_share(self):
        self.assertEqual(self.peaks(
            _gain("POWER.POISON_POWER", 0, 4, 4), _gain("POWER.POISON_POWER", 1, 2, 6),
            ("side1", {"side": "Player"}), ("side0", {"side": "Enemy"}),
            *_tick(6, 34), *_tick(5, 29), *_tick(4, 25),
        ), [(1, 10, {"poison": 10}), (1, 5, {"poison": 5})])

    def test_outbreak_triggers_poison_in_the_player_turn_and_the_teammate_keeps_theirs(self):
        self.assertEqual(self.peaks(
            _gain("POWER.POISON_POWER", 1, 3, 3),
            ("play1", {"sourceSlot": 0, "card": "CARD.OUTBREAK", "auto": False, "playIndex": 0}),
            _gain("POWER.POISON_POWER", 0, 9, 12), *_tick(12, 28), ("side1", {"side": "Player"}),
        ), [(1, 9, {"poison": 9}), (1, 3, {"poison": 3})])

    def test_times_up_is_the_card_players_own_hit_and_the_doom_stays(self):
        self.assertEqual(self.peaks(
            _gain("POWER.DOOM_POWER", 1, 20, 20),
            ("play1", {"sourceSlot": 0, "card": "CARD.TIMES_UP", "auto": False, "playIndex": 0}),
            ("hp", {"c": "toad", "targetId": 4, "d": -20, "hp": 30}),
            ("hit", {"by": "P", "sourceSlot": 0, "t": "toad", "targetId": 4, "enemy": True, "total": 20,
                     "unb": 20, "ovk": 0, "card": "CARD.TIMES_UP"}),
            ("snap", {"creatures": [{"c": "toad", "combatId": 4, "you": False, "hp": 30,
                                     "pow": {"POWER.DOOM_POWER": 20}}]}),
            ("side1", {"side": "Player"}),
        ), [(1, 20, {"own": 20}), None])

class OnlyLivingEnemiesCount(unittest.TestCase):
    """Teammate damage, records and turn peaks read the same causes as the floor numbers (fight_hp.py)."""

    @staticmethod
    def log(*items):
        items = [("fight0", {"enc": "ENCOUNTER.TOAD", "damageSlots": 2, "support": 1}), *items, ("fight1", {})]
        return [{"q": q, "f": 0, "t": 1, "k": k, "a": a} for q, (k, a) in enumerate(items)]

    @staticmethod
    def snapshot(players=1):
        you = [{"c": "P", "you": True, "slot": i} for i in range(players)]
        return ("snap", {"why": "turn0", "creatures": [
            *you, {"c": "toad", "combatId": 4, "you": False, "hp": 8, "max": 8, "move": "BITE_MOVE"}]})

    @staticmethod
    def blow(unb, ovk=0, **extra):
        return ("hit", {"by": "P", "t": "toad", "targetId": 4, "enemy": True, "total": unb, "unb": unb,
                        "ovk": ovk, "card": "CARD.BASH", **extra})

    def body(self):
        """A kill, the body set to a billion HP, then a much larger hit on it."""
        return [("hp", {"c": "toad", "targetId": 4, "d": -8, "hp": 0}), self.blow(8, 3, sourceSlot=0),
                ("hp", {"c": "toad", "targetId": 4, "d": 999999999, "hp": 999999999}),
                ("hp", {"c": "toad", "targetId": 4, "d": -500, "hp": 999999499}),
                self.blow(500, 90, sourceSlot=0)]

    def test_records_and_turn_peaks_ignore_hits_on_a_dead_body(self):
        import records
        import showcase
        log = {"v": 3, "log": self.log(("turn0", {"targetSlot": 0}), *self.body())}
        got = records.records(log, 0)
        self.assertEqual((got["damageInTurn"]["n"], got["largestHit"]["n"], got["mostOverkill"]["n"],
                          got["overkillTotal"]), (11, 11, 3, 3))
        self.assertEqual(showcase.turn_peaks(log)["hit"], 11)

    def test_teammate_damage_counts_living_enemies_only_and_an_ally_is_no_enemy(self):
        def boosted(n, target, name):
            hit = {"action": 2, "sourceSlot": 1, "targetId": target, "card": "CARD.BASH"}
            return [("damageCalc", {**hit, "before": 8, "after": 12, "modifiers": [{"sourceSlot": 0}]}),
                    ("damageResolved", {**hit, "originalTargetId": target, "damageId": n, "blocked": 0,
                                        "intendedHpLoss": 12, "hpLost": 12}),
                    ("hit", {**hit, "t": name, "damageId": n, "enemy": name == "toad", "unb": 8})]
        pet = {"c": "toad", "combatId": 4, "you": False, "move": "BITE_MOVE"}
        friend = {"c": "Osty", "combatId": 7, "you": False, "move": "UNSET_MOVE"}
        weaken = {"sourceSlot": 0, "d": 1, "n": 1, "p": "POWER.WEAK_POWER"}
        events = self.log(("snap", {"creatures": [pet, friend]}),
                          ("pow", {**weaken, "c": "Osty", "targetId": 7}),
                          ("hp", {"c": "toad", "targetId": 4, "d": -8, "hp": 0}), *boosted(1, 4, "toad"),
                          ("hp", {"c": "toad", "targetId": 4, "d": 999999999, "hp": 999999999}),
                          *boosted(2, 4, "toad"))
        numbers = measured.party_numbers(events, {})
        self.assertEqual(numbers["supportBySlot"], [{"from": 0, "to": 1, "damage": 4}])
        self.assertEqual(numbers["debuffsBySlot"], [0, 0])

    def test_a_party_log_with_no_seats_gives_no_seat_turn_records(self):
        import records
        log = {"v": 3, "log": self.log(self.snapshot(players=2), ("turn0", {"energy": 3}),
                                       ("play1", {"auto": False, "card": "CARD.BASH"}),
                                       ("blk", {"c": "P", "n": 5}), self.blow(8, 3))}
        for seat in (0, 1):
            got = records.records(log, seat)
            self.assertEqual({k: got[k] for k in ("cardsInTurn", "damageInTurn", "blockInTurn", "blockTotal",
                                                  "largestHit", "mostOverkill", "overkillTotal", "energyInTurn")},
                             dict.fromkeys(("cardsInTurn", "damageInTurn", "blockInTurn", "blockTotal",
                                            "largestHit", "mostOverkill", "overkillTotal", "energyInTurn")))

    def test_a_solo_log_with_no_seats_keeps_its_records(self):
        import records
        log = {"v": 3, "log": self.log(self.snapshot(), ("play1", {"auto": False, "card": "CARD.BASH"}),
                                       ("blk", {"c": "P", "n": 5}), self.blow(8, 3))}
        got = records.records(log, 0)
        self.assertEqual((got["cardsInTurn"]["n"], got["damageInTurn"]["n"], got["blockTotal"]), (1, 11, 5))


class ConcoctNeedsACheckedVersion(unittest.TestCase):
    """The run's game version reaches fight_hp.owners() from the floor numbers, records and turn peaks."""

    @staticmethod
    def log():
        power = {"targetId": 4, "c": "toad", "p": "POWER.POISON_POWER"}
        items = [("fight0", {"enc": "ENCOUNTER.TOAD", "damageSlots": 2}), ("turn0", {"targetSlot": 0}),
                 ("pow", {"c": "P", "p": "POWER.CONCOCT_POWER", "d": 3, "n": 3, "sourceSlot": 0, "targetSlot": 1}),
                 ("hp", {"c": "toad", "targetId": 4, "d": -5, "hp": 40}),
                 ("hit", {"by": "P", "t": "toad", "targetId": 4, "enemy": True, "total": 5, "unb": 5, "ovk": 0, "action": 7,
                          "sourceSlot": 1, "card": "CARD.BASH"}),
                 ("pow", {**power, "d": 3, "n": 3, "sourceSlot": 1, "action": 7}),
                 ("hp", {"c": "toad", "targetId": 4, "d": -3, "hp": 37}),
                 ("hit", {"t": "toad", "targetId": 4, "enemy": True, "unb": 3, "ovk": 0}),
                 ("pow", {**power, "d": -1, "n": 2}), ("fight1", {})]
        return [{"q": q, "f": 0, "t": 1, "k": k, "a": a} for q, (k, a) in enumerate(items, 1)]

    def test_each_path_credits_only_a_checked_version(self):
        import records
        import showcase
        for build, seats in (("v0.115.0", [3, 5]), ("v0.114.0", [3, 5]), ("v0.113.1", [0, 8]), (None, [0, 8])):
            with self.subTest(build=build):
                log = {"v": 3, "log": self.log(), **({"build": build} if build else {})}
                derived = measured.dt.derive(log, {}, junk=frozenset())
                self.assertEqual(derived["fights"][0]["damageBySlot"], seats)
                self.assertEqual(records.records(log, 1)["damageInTurn"]["n"], seats[1])
                self.assertEqual(showcase.turn_peaks(log, 1)["hit"], seats[1])
                bare = {"v": 3, "log": self.log()}  # the run's version, where the log names none
                self.assertEqual(records.records(bare, 1, build=build)["damageInTurn"]["n"], seats[1])
                self.assertEqual(showcase.turn_peaks(bare, 1, build=build)["hit"], seats[1])
                self.assertEqual(handler._slot_records(bare, 1, strict=True, build=build)["damageInTurn"]["n"],
                                 seats[1])
                row = _measured(bare, [{"floor": 1, "turns": 1, "enc": "ENCOUNTER.TOAD"}],  # unwrapped: no build stays none
                                run={"mp": True, "build": build})[0]
                self.assertEqual(row["damageBySlot"], seats)


class TurnRecordsCountEachPlayOnce(unittest.TestCase):
    @staticmethod
    def records_of(*items):
        import records
        items = [("fight0", {"enc": "ENCOUNTER.TOAD"}), *items, ("fight1", {})]
        return records.records({"v": 3, "log": [{"q": q, "f": 0, "t": 1, "k": k, "a": a}
                                                for q, (k, a) in enumerate(items)]}, 0)

    def test_a_turn_taken_back_gives_no_turn_record(self):
        import showcase
        toad = {"c": "toad", "combatId": 4, "you": False, "hp": 30, "max": 30, "move": "BITE_MOVE"}
        items = [("snap", {"creatures": [toad]}), ("turn0", {"energy": 3}),
                 ("play1", {"auto": False, "playIndex": 0}), ("blk", {"c": "P", "n": 5}),
                 ("hp", {"c": "toad", "targetId": 4, "d": -8, "hp": 22}),
                 ("hit", {"by": "P", "t": "toad", "targetId": 4, "enemy": True, "total": 8, "unb": 8,
                          "ovk": 2, "card": "CARD.BASH"}),
                 ("snap", {"creatures": [toad]})]
        got = self.records_of(*items)
        self.assertEqual({k: got[k] for k in ("cardsInTurn", "damageInTurn", "blockInTurn", "largestHit",
                                              "mostOverkill", "energyInTurn", "overkillTotal", "blockTotal")},
                         {"cardsInTurn": None, "damageInTurn": None, "blockInTurn": None, "largestHit": None,
                          "mostOverkill": None, "energyInTurn": None, "overkillTotal": None, "blockTotal": None})
        log = {"v": 3, "log": [{"q": q, "f": 0, "t": 1, "k": k, "a": a}
                               for q, (k, a) in enumerate([("fight0", {}), *items])]}
        self.assertEqual(showcase.turn_peaks(log), showcase.turn_peaks({"v": 3, "log": []}))

    def test_one_card_played_twice_by_hand_counts_twice(self):
        play = {"auto": False, "instance": 7}
        first, extra = ("play1", {**play, "playIndex": 0}), ("play1", {**play, "playIndex": 1})
        self.assertEqual(self.records_of(first, extra, first)["cardsInTurn"]["n"], 2)
        self.assertEqual(self.records_of(("play1", play), ("play1", play))["cardsInTurn"]["n"], 1)

    def test_two_plays_with_no_q_count_twice(self):
        import records
        play = {"q": 0, "f": 0, "t": 1, "k": "play1", "a": {"auto": False, "playIndex": 0}}
        log = {"v": 3, "log": [{"q": 0, "f": 0, "t": 1, "k": "fight0", "a": {}}, play, dict(play)]}
        self.assertEqual(records.records(log, 0)["cardsInTurn"]["n"], 2)

    def test_energy_gained_before_the_turn_opens_is_already_in_it(self):
        got = self.records_of(("action0", {}), ("energy+", {"n": 2}), ("turn0", {"energy": 5}),
                              ("energy+", {"n": 1}))["energyInTurn"]
        self.assertEqual((got["n"], got["start"], got["fromCards"], got["mostFromCards"]["n"]), (6, 5, 1, 1))


class TurnRecordsNameTheSeatsOwnTurn(unittest.TestCase):
    """Synthetic logs for the ways the log's one turn number `t` differs from a player's own turn."""

    @staticmethod
    def records_of(*items, seat=0):
        """items: (fight, logged t, kind, a). Returns records for one seat."""
        import records
        log = [{"q": q, "f": f, "t": t, "k": k, "a": a} for q, (f, t, k, a) in enumerate(items)]
        return records.records({"v": 3, "log": log}, seat)

    @staticmethod
    def opening(f, t, energy=3, turn=None, seat=0):
        turn = t if turn is None else turn
        return [(f, t, "erese", {"targetSlot": seat, "turn": turn, "energy": energy}),
                (f, t, "turn0", {"targetSlot": seat, "turn": turn, "energy": energy})]

    @staticmethod
    def start(f=0, enc="ENCOUNTER.TOAD"):
        return [(f, 0, "fight0", {"enc": enc}), (f, 0, "action0", {})]

    @staticmethod
    def ending(f, t):
        return [(f, t, "side1", {"side": "Player", "energy": 0}), (f, t, "side0", {"side": "Enemy"}),
                (f, t, "side1", {"side": "Enemy", "energy": 0})]

    def clean_fight(self):
        """A second fight with 1 block, less than an unsettled first fight logs, so that no block record is published."""
        return [(0, 9, "fight1", {}), *self.start(1, "ENCOUNTER.NEXT"), *self.opening(1, 1), (1, 1, "blk", {"c": "P", "n": 1})]

    def assertPeak(self, row, n, fight, turn):
        self.assertEqual((row["n"], row["fight"], row["turn"]), (n, fight, turn))

    def test_next_turn_energy_logged_before_the_reset_with_no_side0(self):
        got = self.records_of(*self.start(), *self.opening(0, 1),
                              (0, 1, "side1", {"side": "Player", "energy": 0}),
                              (0, 1, "energy+", {"targetSlot": 0, "n": 2}), *self.opening(0, 2, energy=5))
        self.assertPeak(got["energyInTurn"], 5, 0, 2)
        self.assertEqual(got["energyInTurn"]["fromCards"], 0)

    def test_energy_gained_in_the_enemys_turn_is_not_usable(self):
        got = self.records_of(*self.start(), *self.opening(0, 1), (0, 1, "side1", {"side": "Player"}),
                              (0, 1, "side0", {"side": "Enemy"}), (0, 1, "energy+", {"targetSlot": 0, "n": 5}),
                              (0, 1, "side1", {"side": "Enemy"}), *self.opening(0, 2),
                              (0, 2, "energy+", {"targetSlot": 0, "n": 1}))
        self.assertPeak(got["energyInTurn"], 4, 0, 2)

    def test_the_next_reset_closes_a_turn_that_has_no_end_event(self):
        got = self.records_of(*self.start(), *self.opening(0, 1),
                              (0, 1, "erese", {"targetSlot": 0, "turn": 2, "energy": 3}),
                              (0, 1, "energy+", {"targetSlot": 0, "n": 4}),
                              (0, 2, "turn0", {"targetSlot": 0, "turn": 2, "energy": 7}))
        self.assertPeak(got["energyInTurn"], 7, 0, 2)

    def test_each_seat_of_a_party_has_its_own_turn_numbers(self):
        def gain(t, seat, n):
            return (0, t, "energy+", {"targetSlot": seat, "n": n})
        items = [*self.start(), *self.opening(0, 1, seat=0), *self.opening(0, 1, seat=1), *self.ending(0, 1),
                 # seat 0 alone takes an extra turn: the log's t moves on, seat 1's number does not
                 *self.opening(0, 2, seat=0), gain(2, 0, 2), *self.ending(0, 2),
                 *self.opening(0, 3, seat=0), *self.opening(0, 3, turn=2, seat=1), gain(3, 1, 5), gain(3, 0, 1)]
        self.assertPeak(self.records_of(*items, seat=0)["energyInTurn"], 5, 0, 2)
        self.assertPeak(self.records_of(*items, seat=1)["energyInTurn"], 8, 0, 2)

    def test_the_stamp_on_block_given_to_an_ally_does_not_move_the_givers_turn(self):
        got = self.records_of(*self.start(), *self.opening(0, 1, seat=0), *self.opening(0, 1, seat=1),
                              (0, 1, "blk", {"c": "P", "n": 7, "sourceSlot": 0, "targetSlot": 1, "playerTurn": 3}))
        self.assertPeak(got["blockInTurn"], 7, 0, 1)

    def test_energy_coming_back_on_a_gain_is_a_take_back(self):
        got = self.records_of(*self.start(), *self.opening(0, 1),
                              (0, 1, "eps", {"sourceSlot": 0, "n": 2, "energy": 1}),
                              (0, 1, "blk", {"c": "P", "n": 40}),
                              (0, 1, "energy+", {"targetSlot": 0, "n": 1, "energy": 4}), *self.ending(0, 1),
                              *self.opening(0, 2), (0, 2, "blk", {"c": "P", "n": 6}), *self.clean_fight())
        self.assertIsNone(got["blockInTurn"])  # the unsettled fight logs more than the clean one

    def test_two_enemy_sides_before_a_reset_advance_the_turn_once(self):
        items = [*self.start(), *self.opening(0, 1, seat=0), *self.opening(0, 1, seat=1), *self.ending(0, 1),
                 *self.opening(0, 2, seat=0), *self.ending(0, 2),
                 (0, 3, "blk", {"c": "P", "n": 9, "targetSlot": 1}), *self.opening(0, 3, turn=2, seat=1)]
        self.assertPeak(self.records_of(*items, seat=1)["blockInTurn"], 9, 0, 2)

    def test_a_copied_reset_is_no_take_back(self):
        import records
        items = [*self.start(), *self.opening(0, 1), (0, 1, "blk", {"c": "P", "n": 9})]
        log = [{"q": q, "f": f, "t": t, "k": k, "a": a} for q, (f, t, k, a) in enumerate(items)]
        log.append(dict(next(e for e in log if e["k"] == "erese")))
        self.assertPeak(records.records({"v": 3, "log": log}, 0)["blockInTurn"], 9, 0, 1)

    def test_block_gained_between_fights_belongs_to_turn_one_of_the_next(self):
        for stamp in ({"playerTurn": 1}, {}):
            with self.subTest(stamp=stamp):
                got = self.records_of(
                    *self.start(), *self.opening(0, 1), *self.ending(0, 1), *self.opening(0, 2),
                    (0, 2, "blk", {"c": "P", "n": 9}), (0, 2, "fight1", {}),
                    (0, 2, "blk", {"c": "P", "n": 10, **stamp}), *self.start(1, "ENCOUNTER.NEXT"),
                    *self.opening(1, 1), (1, 1, "blk", {"c": "P", "n": 5}))
                self.assertPeak(got["blockInTurn"], 15, 1, 1)
                self.assertEqual((got["blockInTurn"]["enc"], got["blockTotal"]), ("NEXT", 24))

    def test_a_turn_number_going_back_takes_those_turns_out(self):
        def block(t, n):
            return (0, t, "blk", {"c": "P", "n": n, "playerTurn": t})
        got = self.records_of(*self.start(), *self.opening(0, 1), block(1, 40), *self.ending(0, 1),
                              *self.opening(0, 2), block(2, 30), *self.opening(0, 1), block(1, 20),
                              *self.ending(0, 1), *self.opening(0, 2), *self.ending(0, 2),
                              *self.opening(0, 3), block(3, 6), *self.clean_fight())
        self.assertIsNone(got["blockInTurn"])  # the unsettled fight logs more than the clean one
        # No action marks where the player went back to, so the fight is not settled and no total is given.
        self.assertIsNone(got["blockTotal"])

    def test_energy_coming_back_with_no_gain_logged_is_a_take_back(self):
        def pay(t, n, left, instance=1):
            return (0, t, "eps", {"sourceSlot": 0, "n": n, "energy": left, "card": "CARD.A", "instance": instance})
        got = self.records_of(*self.start(), *self.opening(0, 1), pay(1, 2, 1), pay(1, 1, 1),
                              (0, 1, "blk", {"c": "P", "n": 40}), *self.ending(0, 1), *self.opening(0, 2),
                              (0, 2, "blk", {"c": "P", "n": 6}), *self.clean_fight())
        self.assertIsNone(got["blockInTurn"])  # the unsettled fight logs more than the clean one

    def test_a_gain_logged_before_the_payment_that_triggers_it_is_no_take_back(self):
        got = self.records_of(*self.start(), *self.opening(0, 1),
                              (0, 1, "eps", {"sourceSlot": 0, "n": 2, "energy": 1}),
                              (0, 1, "energy+", {"targetSlot": 0, "n": 1, "energy": 1}),
                              (0, 1, "eps", {"sourceSlot": 0, "n": 1, "energy": 1}),
                              (0, 1, "blk", {"c": "P", "n": 4}))
        self.assertPeak(got["energyInTurn"], 4, 0, 1)
        self.assertPeak(got["blockInTurn"], 4, 0, 1)

    def test_an_old_log_with_only_side0_still_has_turns(self):
        got = self.records_of((0, 0, "fight0", {}), (0, 1, "side0", {"side": "Player"}),
                              (0, 1, "play1", {"auto": False}), (0, 1, "side1", {"side": "Player"}),
                              (0, 2, "side0", {"side": "Player"}), (0, 2, "blk", {"c": "P", "n": 7}))
        self.assertPeak(got["cardsInTurn"], 1, 0, 1)
        self.assertPeak(got["blockInTurn"], 7, 0, 2)

    def test_a_paid_card_whose_play_never_reached_the_log_counts_and_an_auto_play_does_not(self):
        def pay(instance):
            return (0, 1, "eps", {"sourceSlot": 0, "n": 1, "card": "CARD.A", "instance": instance})

        def play(instance, auto=False):
            return (0, 1, "play1", {"sourceSlot": 0, "auto": auto, "playIndex": 0, "instance": instance})
        got = self.records_of(*self.start(), *self.opening(0, 1), pay(1), play(1), pay(2), pay(2),
                              pay(3), play(3, auto=True))
        self.assertPeak(got["cardsInTurn"], 3, 0, 1)


class PeakDamageCountsEverything(unittest.TestCase):
    """records.damageInTurn: own and pet hits, and the losses no dealer is named for."""

    @staticmethod
    def records_of(*items, seat=0, slots=None):
        """items: (logged t, kind, a), all in one fight."""
        import records
        head = {"enc": "ENCOUNTER.TOAD", **({"damageSlots": slots} if slots else {})}
        items = [(0, "fight0", head), *items, (items[-1][0], "fight1", {})]
        return records.records({"v": 3, "log": [{"q": q, "f": 0, "t": t, "k": k, "a": a}
                                                for q, (t, k, a) in enumerate(items)]}, seat)

    @staticmethod
    def loss(t, n, left=50):
        return (t, "hp", {"c": "toad", "targetId": 4, "d": -n, "hp": left})

    @classmethod
    def blow(cls, t, n, left=50, **extra):
        return [cls.loss(t, n, left),
                (t, "hit", {"by": "P", "t": "toad", "targetId": 4, "enemy": True, "total": n, "unb": n,
                            "card": "CARD.BASH", **extra})]

    @classmethod
    def doomed(cls, t, n):
        return [cls.loss(t, n, 0), (t, "doom", {"c": ["toad"]})]

    @staticmethod
    def stack(t, power, d, n, seat):
        return (t, "pow", {"c": "toad", "targetId": 4, "p": f"POWER.{power}_POWER", "d": d, "n": n,
                           "sourceSlot": seat})

    @classmethod
    def tick(cls, t, left, stack):
        return [cls.loss(t, 1, left), (t, "hit", {"t": "toad", "targetId": 4, "enemy": True, "total": 1, "unb": 1}),
                (t, "pow", {"c": "toad", "targetId": 4, "p": "POWER.POISON_POWER", "d": -1, "n": stack})]

    @staticmethod
    def seats(t, *slots):
        return [(t, "turn0", {"targetSlot": s, "turn": t, "energy": 3}) for s in slots]

    def peak(self, got):
        row = got["damageInTurn"]
        return row and (row["n"], row["turn"], row["parts"])

    def test_a_solo_log_with_no_seats_counts_doom(self):
        got = self.records_of((1, "turn0", {}), *self.blow(1, 5), *self.doomed(1, 20))
        self.assertEqual(self.peak(got), (25, 1, {"own": 5, "doom": 20}))

    def test_a_doom_kill_of_428(self):
        got = self.records_of((1, "turn0", {}), *self.doomed(1, 428))
        self.assertEqual(self.peak(got), (428, 1, {"doom": 428}))

    def test_own_hits_only_is_unchanged(self):
        got = self.records_of((1, "turn0", {}), *self.blow(1, 5, ovk=3))
        self.assertEqual(self.peak(got), (8, 1, {"own": 8}))
        self.assertEqual((got["damageInTurn"]["dealt"], got["damageInTurn"]["overkill"]), (5, 3))

    def test_a_pet_hit_goes_to_the_seat_that_owns_the_pet(self):
        hit = (1, "hit", {"by": "Osty", "petOwnerSlot": 2, "t": "toad", "targetId": 4, "enemy": True,
                          "total": 9, "unb": 9})
        items = [*self.seats(1, 0, 1, 2), self.loss(1, 9), hit]
        self.assertEqual(self.peak(self.records_of(*items, seat=2, slots=3)), (9, 1, {"pet": 9}))
        for other in (0, 1):
            self.assertIsNone(self.peak(self.records_of(*items, seat=other, slots=3)))

    def test_demise_after_the_enemys_turn_end_lands_in_the_turn_that_ended(self):
        got = self.records_of(
            (1, "turn0", {"turn": 1}), *self.blow(1, 5), self.stack(1, "DEMISE", 10, 10, 0),
            (1, "side1", {"side": "Player"}), (1, "side0", {"side": "Enemy"}), (1, "side1", {"side": "Enemy"}),
            self.loss(2, 10), (2, "hit", {"t": "toad", "targetId": 4, "enemy": True, "total": 10, "unb": 10}),
            (2, "turn0", {"turn": 2}), *self.blow(2, 7))
        self.assertEqual(self.peak(got), (15, 1, {"own": 5, "other": 10}))

    def test_a_poison_tick_is_counted_once(self):
        got = self.records_of((1, "turn0", {}), self.stack(1, "POISON", 5, 5, 0), *self.tick(1, 49, 4))
        self.assertEqual(self.peak(got), (1, 1, {"poison": 1}))

    def test_shared_ticks_round_once_per_turn(self):
        stacks = [self.stack(1, "POISON", 2, 2 * (seat + 1), seat) for seat in range(3)]
        ticks = [e for n in range(4) for e in self.tick(1, 49 - n, 5 - n)]
        for seat in range(3):  # four thirds each: rounded per tick this would be 0
            got = self.records_of(*self.seats(1, 0, 1, 2), *stacks, *ticks, seat=seat, slots=3)
            self.assertEqual(self.peak(got), (1, 1, {"poison": 1}))

    def test_an_undone_doom_turn_is_no_record(self):
        toad = ("snap", {"creatures": [{"c": "toad", "combatId": 4, "you": False, "hp": 30, "max": 30,
                                        "move": "BITE_MOVE"}]})
        got = self.records_of((1, *toad), (1, "turn0", {"energy": 3}), *self.doomed(1, 30), (1, *toad))
        self.assertIsNone(got["damageInTurn"])

    def ambiguous(self, first):
        """A lethal hit that either of two seats' stacks could have dealt, after a turn of `first` own damage."""
        return self.records_of(
            *self.seats(1, 0, 1), *self.blow(1, first, sourceSlot=0),
            self.stack(1, "POISON", 30, 30, 0), self.stack(1, "DEMISE", 30, 30, 1),
            *self.seats(2, 0, 1), self.loss(2, 20, 0),
            (2, "hit", {"t": "toad", "targetId": 4, "enemy": True, "total": 20, "unb": 20}), slots=2)

    def test_ambiguous_lethal_poison_leaves_the_peak_unknown_when_it_could_change_it(self):
        self.assertIsNone(self.ambiguous(5)["damageInTurn"])
        self.assertEqual(self.peak(self.ambiguous(100)), (100, 1, {"own": 100}))


class Overkill(unittest.TestCase):
    """Overkill is a fun number: carried on the floor row, never added to any damage figure."""

    def _rows(self, hits, closed=True):
        events = [("fight0", {"enc": "ENCOUNTER.TOAD"}), ("turn0", {}),
                  ("hp", {"c": "toad", "enemy": True, "d": -20}), *hits]
        if closed:
            events.append(("fight1", {}))
        log = {"v": 3, "log": [{"k": k, "a": a, "t": 1} for k, a in events]}
        nodes = [{"floor": 3, "turns": 1, "enc": "ENCOUNTER.TOAD"}]
        return measured.measured(handler.clean_event_log(log), nodes)

    def test_the_floor_carries_overkill_dealt_and_the_most_on_one_hit(self):
        rows = self._rows([
            ("hit", {"by": "P", "t": "toad", "enemy": True, "total": 12, "unb": 12, "ovk": 9}),
            ("hit", {"by": "P", "t": "toad", "enemy": True, "total": 3, "unb": 3, "ovk": 3}),
            ("hit", {"by": "P", "t": "toad", "enemy": True, "total": 5, "unb": 5, "ovk": 0}),
        ])
        self.assertEqual((rows[0]["overkillDealt"], rows[0]["overkillBest"]), (12, 9))

    def test_overkill_never_changes_a_damage_figure(self):
        hits = [("hit", {"by": "P", "t": "toad", "enemy": True, "total": 12, "unb": 12, "ovk": 9})]
        plain = [("hit", {"by": "P", "t": "toad", "enemy": True, "total": 12, "unb": 12})]
        with_ovk, without = self._rows(hits)[0], self._rows(plain)[0]
        self.assertNotIn("overkillDealt", without)
        self.assertEqual({k: v for k, v in with_ovk.items() if not k.startswith("overkill")}, without)

    def test_overkill_on_a_pet_or_on_the_player_is_not_ours(self):
        rows = self._rows([
            ("hit", {"by": "P", "t": "Osty", "enemy": False, "total": 3, "unb": 3, "ovk": 7}),
            ("hit", {"by": "toad", "t": "P", "total": 5, "unb": 5, "ovk": 6}),
        ])
        self.assertNotIn("overkillDealt", rows[0])


class PartySupport(unittest.TestCase):
    def _support(self, events):
        log = handler.clean_event_log({"v": 3, "log": [{"q": i, "k": kind, "a": args}
            for i, (kind, args) in enumerate([
                ("fight0", {"damageSlots": 3, "support": 1}), *events, ("fight1", {})
            ])]})
        return measured.party_numbers(log["log"], {})["supportBySlot"]

    def test_tag_team_credits_the_replay_only_when_it_resolves(self):
        attack = {"action": 1, "sourceSlot": 1, "card": "CARD.STRIKE_IRONCLAD"}
        replay = {"action": 1, "targetSlot": 1, "card": attack["card"], "before": 1, "after": 2,
                  "modifiers": [{"model": "POWER.TAG_TEAM_POWER", "sourceSlot": 0}]}
        events = [("playCount", replay), ("play1", {**attack, "playIndex": 0})]
        self.assertEqual(self._support(events), [])  # the first play ended the fight
        self.assertEqual(self._support(events + [("play1", {**attack, "playIndex": 1})]),
                         [{"from": 0, "to": 1, "extraPlays": 1}])

    def test_plot_credits_actual_extra_draws_in_an_unambiguous_later_hand(self):
        power = {"p": "POWER.DRAW_CARDS_NEXT_TURN_POWER", "card": "CARD.PLOT", "sourceSlot": 0, "d": 2, "n": 2}
        hand = {"before": 5, "after": 7, "nextTurnDraw": True, "nextTurnOnly": True}
        events = [
            ("pow", {**power, "targetSlot": 1}),
            ("pow", {**power, "targetSlot": 2}),
            ("pow", {**power, "targetSlot": 2, "sourceSlot": 1, "n": 4}),
            ("turn0", {"targetSlot": 1, "turn": 1}),
            ("handDraw", {**hand, "targetSlot": 1}),
            ("handDraw", {**hand, "targetSlot": 2, "after": 9}),
            *(("draw1", {"targetSlot": 1, "hand": True}),) * 6,
            *(("draw1", {"targetSlot": 2, "hand": True}),) * 9,
            ("turn0", {"targetSlot": 1, "turn": 2}),
            ("draw1", {"targetSlot": 1, "hand": True}),
        ]
        self.assertEqual(self._support(events), [{"from": 0, "to": 1, "draw": 1}])

    def test_only_cross_player_transfers_and_confirmed_enemy_redirects_are_credited(self):
        redirect = {"targetSlot": 0, "targetId": 10, "originalTargetSlot": 1, "originalTargetId": 11,
                    "blocked": 3, "intendedHpLoss": 9}
        self.assertEqual(self._support([
            ("cardTransfer", {"sourceSlot": 0, "targetSlot": 1, "card": "CARD.THE_BALL"}),
            ("cardTransfer", {"sourceSlot": 0, "targetSlot": 0, "card": "CARD.THE_BALL"}),
            ("damageResolved", {**redirect, "damageId": 1}),  # outside an enemy attack
            ("atk", {"side": "Player", "by": "E0", "done": False}),
            ("damageResolved", {**redirect, "damageId": 2}),
            ("damageResolved", {**redirect, "damageId": 2}),
            ("damageResolved", {**redirect, "damageId": 3, "sourceSlot": 2}),
            ("damageResolved", {**redirect, "damageId": 4, "targetSlot": None}),  # a pet took the hit
            ("damageCalc", {"targetSlot": 1, "targetId": 11, "before": 10, "after": 0,
                            "modifiers": [{"model": "POWER.COVERED_POWER", "sourceSlot": 0}]}),
            ("damageResolved", {"targetSlot": 1, "targetId": 11, "originalTargetId": 11,
                                "damageId": 5, "intendedHpLoss": 0, "blocked": 0}),
            ("atk", {"side": "Player", "by": "E0", "done": True}),
        ]), [{"from": 0, "to": 1, "transferred": 1, "damageRedirected": 12, "damageReduced": 10}])

    def test_damage_reduction_and_debuffs_from_confirmed_enemy_hits(self):
        target = {"targetSlot": 2, "targetId": 2}
        hit = {**target, "originalTargetId": 2, "blocked": 2, "intendedHpLoss": 3}
        weak = {"model": "POWER.WEAK_POWER", "sourceSlot": 0}
        enemy = {"c": "E0", "targetId": 3}
        events = [
            ("fight0", {"damageSlots": 3, "support": 1}),
            ("snap", {"creatures": [{"combatId": 3, "move": "ATTACK"}]}),
            ("pow", {**enemy, "p": "POWER.WEAK_POWER", "sourceSlot": 0, "d": 3, "n": 3}),
            ("pow", {**enemy, "p": "POWER.DEBILITATE_POWER", "sourceSlot": 1, "d": 2, "n": 2}),
            ("pow", {**enemy, "p": "POWER.VULNERABLE_POWER", "sourceSlot": 1, "d": 2, "n": 2}),
            ("pow", {**enemy, "p": "POWER.STRENGTH_POWER", "sourceSlot": 1, "d": -2, "n": -2}),
            ("pow", {**enemy, "p": "POWER.WEAK_POWER", "sourceSlot": 0, "d": -1, "n": 2}),
            ("pow", {**enemy, "p": "POWER.STRENGTH_POWER", "sourceSlot": 0, "d": 1, "n": -1}),
            ("pow", {"targetSlot": 2, "targetId": 2, "p": "POWER.WEAK_POWER", "sourceSlot": 0, "d": 2}),
            ("atk", {"side": "Player", "by": "E0", "done": False}),
            ("damageCalc", {**target, "before": 10, "after": 5, "modifiers": [weak]}),
            ("damageResolved", {**hit, "damageId": 1}),
            ("damageCalc", {**target, "before": 10, "after": 5, "modifiers": [weak]}),
            ("damageResolved", {**hit, "damageId": 1}),  # same result reported again
            ("damageCalc", {**target, "before": 10, "after": 5,
                            "modifiers": [weak, {"model": "POWER.STRENGTH_POWER"}]}),
            ("damageResolved", {**hit, "damageId": 2}),  # mixed calculation
            ("damageCalc", {**target, "before": 10, "after": 5, "modifiers": [weak]}),
            ("damageResolved", {**hit, "damageId": 3, "originalTargetId": 0}),
            ("damageCalc", {**target, "before": 10, "after": 5, "modifiers": [weak]}),
            ("atk", {"side": "Player", "by": "E0", "done": True}),  # unresolved preview
            ("pow", {**enemy, "p": "POWER.DEBILITATE_POWER", "d": -2, "n": 0}),
            ("damageCalc", {**target, "before": 10, "after": 7.5, "modifiers": [weak]}),
            ("damageResolved", {**hit, "damageId": 4, "intendedHpLoss": 5}),
            ("fight1", {}),
        ]
        rows = measured.party_numbers([{"k": kind, "a": args} for kind, args in events], {})
        self.assertEqual(rows["debuffsBySlot"], [1, 3, 0])
        self.assertEqual(rows["supportBySlot"], [
            {"from": 0, "to": 2, "damageReduced": 6},
            {"from": 1, "to": 2, "damageReduced": 2},
        ])

    def test_one_observer_measures_both_seats_and_credits_only_attributable_effects(self):
        card = "CARD.STRIKE_IRONCLAD"
        hit = {"action": 2, "sourceSlot": 1, "targetId": 4, "card": card}
        calculation = {**hit, "before": 8, "after": 12, "modifiers": [{"sourceSlot": 0}]}
        resolution = {**hit, "originalTargetId": 4, "blocked": 3, "intendedHpLoss": 9, "hpLost": 7}
        events = [
            ("fight0", {"enc": "ENCOUNTER.TOAD", "damageSlots": 2, "support": 1}),
            ("turn0", {"turn": 1, "targetSlot": 0}),
            ("turn0", {"turn": 1, "targetSlot": 1}),
            ("action0", {"id": 1, "sourceSlot": 0}),
            ("blk", {"action": 1, "sourceSlot": 0, "targetSlot": 1, "n": 5}),
            ("blk", {"action": 1, "sourceSlot": 1, "targetSlot": 1, "n": 99}),
            ("draw1", {"action": 1, "targetSlot": 1, "hand": True, "card": card}),
            ("draw1", {"action": 1, "targetSlot": 1, "hand": False, "card": card}),
            ("energy+", {"action": 1, "targetSlot": 1, "n": 2}),
            ("energy+", {"targetSlot": 1, "n": 99}),
            ("gen", {"sourceSlot": 0, "targetSlot": 1, "card": card}),
            ("costReduction", {"sourceSlot": 0, "targetSlot": 1, "instance": 1, "before": 1, "after": 0}),
            ("action0", {"id": 2, "sourceSlot": 1}),
            ("play1", {**hit, "instance": 1, "energySpent": 0, "playIndex": 0, "auto": False}),
            ("damageCalc", calculation),
            ("damageResolved", {**resolution, "damageId": 1}),
            ("hit", {**hit, "damageId": 1, "enemy": True, "unb": 7}),
            ("hit", {**hit, "damageId": 1, "enemy": True, "unb": 7}),
            ("damageCalc", {**calculation, "modifiers": [{"sourceSlot": 0}, {"sourceSlot": 1}]}),
            ("damageResolved", {**resolution, "damageId": 2}),
            ("hit", {**hit, "damageId": 2, "enemy": True, "unb": 7}),
            ("fight1", {}),
        ]
        log = {"v": 3, "log": [{"q": i, "k": k, "a": a} for i, (k, a) in enumerate(events)]}
        timeline = [{"floor": 4, "turns": 1, "enc": "ENCOUNTER.TOAD"}]
        rows = measured.measured(handler.clean_event_log(log), timeline)
        self.assertEqual(rows[0]["supportBySlot"], [
            {"from": 0, "to": 1, "block": 5, "draw": 1, "energy": 2, "generated": 1,
             "energySaved": 1, "freePlays": 1, "damage": 2},
        ])
        self.assertEqual([(p["draw"], p["played"], p["spent"]) for p in rows[0]["playBySlot"]],
                         [(0, 0, 0), (2, 1, 0)])
        self.assertEqual(measured.party_numbers(log["log"][:-1], {}), {})

    def test_anonymous_seats_do_not_copy_missing_stats_or_account_ids(self):
        data = {"map_point_history": [[
            {"player_stats": [{"current_hp": 70}, {"current_hp": 12, "player_id": "private"}]},
            {"player_stats": [{"current_hp": 60}]},
        ]]}
        players = [{"character": "CHARACTER.IRONCLAD"}, {"id": "private"}]
        seats = run.party_seats(data, players, 0)
        self.assertIsNone(seats[0])
        self.assertEqual(seats[1]["timeline"][0]["hpAfter"], 12)
        self.assertNotIn("hpAfter", seats[1]["timeline"][1])
        self.assertNotIn("private", json.dumps(seats))


class TurnPeaks(unittest.TestCase):
    """The per-turn peaks and the cards given, read by turn number (not by turn0 event count)."""

    def _numbers(self, events, support=1):
        log = handler.clean_event_log({"v": 3, "log": [{"q": i, "k": kind, "a": args}
            for i, (kind, args) in enumerate([
                ("fight0", {"damageSlots": 2, "support": support}), *events, ("fight1", {})
            ])]})
        return measured.party_numbers(log["log"], {})

    @staticmethod
    def _turn(number):
        # Both seats start every round with the same turn number, one event each.
        return [("turn0", {"turn": number, "targetSlot": 0}), ("turn0", {"turn": number, "targetSlot": 1})]

    @staticmethod
    def _helped_hit(damage_id):
        # Seat 1 hits an enemy with seat 0's modifier: 2 damage credited to 0 -> 1.
        hit = {"action": 2, "sourceSlot": 1, "targetId": 4, "card": "CARD.STRIKE_IRONCLAD"}
        return [
            ("damageCalc", {**hit, "before": 8, "after": 12, "modifiers": [{"sourceSlot": 0}]}),
            ("damageResolved", {**hit, "originalTargetId": 4, "blocked": 3, "intendedHpLoss": 9,
                                "hpLost": 7, "damageId": damage_id}),
            ("hit", {**hit, "damageId": damage_id, "enemy": True, "unb": 7}),
        ]

    @staticmethod
    def _weak(seat):
        return ("pow", {"p": "POWER.WEAK_POWER", "d": 1, "sourceSlot": seat, "targetId": 4})

    def test_peaks_are_the_best_single_turn_keyed_by_turn_number(self):
        block = lambda who, n: ("blk", {"sourceSlot": who, "targetSlot": 1 - who, "n": n})  # noqa: E731
        events = [
            *self._turn(1), block(0, 5), *self._helped_hit(1), self._weak(0), self._weak(0),
            *self._turn(2), block(0, 3), block(0, 4), block(1, 9), self._weak(0), self._weak(1),
            *self._turn(3), block(0, 6), *self._helped_hit(2), *self._helped_hit(3), self._weak(0),
        ]
        got = self._numbers(events)
        # Turn 2 (3 + 4 = 7) beats turn 1 (5) and turn 3 (6): counting turn0 events would
        # have split every round in two, and summing the fight would give 18.
        self.assertEqual(got["turnPeakBySlot"], [
            {"from": 0, "to": 1, "damage": 4, "block": 7, "damageTurn": 3, "blockTurn": 2},
            {"from": 1, "to": 0, "damage": 0, "block": 9, "damageTurn": 0, "blockTurn": 2},
        ])
        self.assertEqual(got["debuffsBySlot"], [4, 1])
        self.assertEqual(got["cardsGivenBySlot"], [0, 0])

    def test_a_tie_keeps_the_earlier_turn(self):
        events = [*self._turn(1), ("blk", {"sourceSlot": 0, "targetSlot": 1, "n": 5}),
                  *self._turn(2), ("blk", {"sourceSlot": 0, "targetSlot": 1, "n": 5})]
        self.assertEqual(self._numbers(events)["turnPeakBySlot"],
                         [{"from": 0, "to": 1, "damage": 0, "block": 5, "damageTurn": 0, "blockTurn": 1}])

    def test_a_card_given_is_counted_once_whether_gen_or_transfer_or_both_reported_it(self):
        events = [
            ("gen", {"sourceSlot": 0, "targetSlot": 1, "card": "CARD.A", "instance": 7}),
            ("cardTransfer", {"sourceSlot": 0, "targetSlot": 1, "card": "CARD.A", "instance": 7}),
            ("gen", {"sourceSlot": 0, "targetSlot": 1, "card": "CARD.B", "instance": 8}),
            ("cardTransfer", {"sourceSlot": 1, "targetSlot": 0, "card": "CARD.C", "instance": 9}),
            ("gen", {"sourceSlot": 1, "targetSlot": 1, "card": "CARD.D", "instance": 10}),  # to self
            ("cardTransfer", {"sourceSlot": 1, "targetSlot": 0, "card": "CARD.E"}),  # no instance
        ]
        got = self._numbers(events)
        self.assertEqual(got["cardsGivenBySlot"], [2, 2])
        # The two existing tallies still count the events as they were.
        self.assertEqual(got["supportBySlot"], [
            {"from": 0, "to": 1, "generated": 2, "transferred": 1},
            {"from": 1, "to": 0, "transferred": 2},
        ])

    def test_no_support_means_the_keys_are_absent(self):
        self.assertEqual(self._numbers([*self._turn(1)], support=0), {})
        rows = measured.measured({"v": 3, "log": []}, [])
        self.assertEqual(rows, [])


ROW_KEYS = {  # every key a public row has ever carried; a new name (attempt, abandoned, restart...) is a leak
    "floor", "draw", "taken", "arrived", "enemyTurns", "junk", "removed", "damageBySlot", "incomingBySlot",
    "overkillDealt", "overkillBest", "played", "listPrice", "spent",
    "playBySlot", "debuffsBySlot", "supportBySlot", "resourcesBySlot", "resourceTurns", "gained",
    "turnPeakBySlot", "cardsGivenBySlot", "unknownBuild"}
SOLO_ROW_KEYS = {"floor", "draw", "taken", "arrived", "enemyTurns", "junk", "removed",
                 "played", "listPrice", "spent"}


def _events():
    sys.path.insert(0, str(REPO / "tools" / "power_curve"))
    import test_derive_telemetry as t
    return t


class AbandonedAttemptsStayPrivate(unittest.TestCase):
    """The rule: attempts the player quit and replayed are for private study and never
    show in, or skew, anything public. These run the entry point ingest calls."""

    def timeline(self, *encs):
        return [{"floor": i, "turns": 1, "enc": enc} for i, enc in enumerate(encs)]

    def log(self, *events):
        return {"v": 3, "log": [e for part in events for e in part]}

    def test_two_abandoned_attempts_and_a_finished_one_make_the_same_row_as_the_finished_one_alone(self):
        t = _events()
        full = self.log(t.attempt(0, 0, hp1=50), [t.restart(100, 0, 1)],  # quit after it ended
                        t.attempt(101, 1, number=2, finish=False, hp1=40), [t.restart(200, 1, 2)],
                        t.attempt(201, 2, number=3, hp1=71))
        clean = self.log(t.attempt(201, 2, number=3, hp1=71))
        tl = self.timeline("ENCOUNTER.X")
        rows, want = measured.measured(full, tl), measured.measured(clean, tl)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows, want)
        self.assertEqual(sum(r["taken"] for r in rows), sum(r["taken"] for r in want))
        self.assertEqual(sum(r["played"] for r in rows), sum(r["played"] for r in want))
        self.assertEqual(set().union(*rows), SOLO_ROW_KEYS)
        self.assertLessEqual(set().union(*rows), ROW_KEYS)

    def test_an_unmarked_unfinished_attempt_changes_no_row(self):
        # no marker and no attempt number: a fight quit with turns played, then a different one.
        # Only the classification keeps it from taking floor 1 (an extra matched floor beats
        # everything in the alignment).
        t = _events()
        quit_early = [e for e in t.attempt(0, 0, hp1=10) if e["k"] != "fight1"]
        full = self.log(quit_early, t.attempt(100, 1, enc="ENCOUNTER.Z", hp1=60))
        clean = self.log(t.attempt(100, 1, enc="ENCOUNTER.Z", hp1=60))
        tl = self.timeline("ENCOUNTER.X", "ENCOUNTER.Z")
        rows = measured.measured(full, tl)
        self.assertEqual([r["floor"] for r in rows], [2])
        self.assertEqual(rows, measured.measured(clean, tl))

    def test_a_9999_hp_enemy_and_a_bad_snapshot_in_an_unfinished_attempt_leave_the_next_fights_row_alone(self):
        t = _events()
        quit_early = t.moved(t.killing_fight(enemies=(("E0", 9999, 9999),))[:-2], 0, 0)
        bad = {**t.ev(8, "snap", why="turn0", round=1, creatures=[5, None], you=[]), "q": 8}
        quit_early.insert(8, bad)
        later = t.moved(t.killing_fight(), 100, 1)
        tl = self.timeline("ENCOUNTER.X")
        rows = measured.measured(self.log(quit_early, later), tl)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows, measured.measured(self.log(later), tl))
        self.assertEqual(rows[0]["removed"], 10)

    def stray_in_the_replay(self, stray):
        """The abandoned attempt (fight 0), its replay (fight 1, attempt 2) with one event still
        tagged fight 0 landing inside it, and the late restart marker for fight 0."""
        t = _events()
        quit_early = t.moved(t.killing_fight()[:-2], 0, 0)
        later = t.moved(t.killing_fight(), 100, 1)
        later[0]["a"]["attempt"] = 2
        later.insert(8, {**stray, "q": 105, "f": 0})
        return self.log(quit_early, later, [t.restart(300, 0, 1)]), self.log(t.moved(t.killing_fight(), 100, 1))

    def test_a_late_event_tagged_with_the_abandoned_fight_is_not_the_replays(self):
        t = _events()
        full, clean = self.stray_in_the_replay(t.ev(0, "hp", c="E0", d=-1000, hp=0))
        tl = self.timeline("ENCOUNTER.X")
        rows = measured.measured(full, tl, run={"char": "IRONCLAD"})
        self.assertEqual(rows[0]["removed"], 10)
        self.assertEqual(rows, measured.measured(clean, tl, run={"char": "IRONCLAD"}))
        import derive_telemetry as dt
        self.assertTrue(any("tagged fight 0" in p for p in dt.derive(dt.public_log(full), {})["restart_problems"]))

    def test_a_bad_snapshot_tagged_with_the_abandoned_fight_in_the_replay_changes_nothing(self):
        t = _events()
        full, clean = self.stray_in_the_replay(t.ev(0, "snap", why="turn0", round=1, creatures=[5, None], you=[]))
        tl = self.timeline("ENCOUNTER.X")
        rows = measured.measured(full, tl, run={"char": "IRONCLAD"})  # must not raise
        self.assertEqual(rows, measured.measured(clean, tl, run={"char": "IRONCLAD"}))

    def test_a_stale_fight1_tagged_with_another_fight_does_not_classify_attempts(self):
        t = _events()
        a0 = [e for e in t.attempt(0, 0, hp1=10) if e["k"] != "fight1"]
        a1 = t.attempt(100, 1, number=2, finish=False)
        a1.insert(8, t.ev(0, "hp", c="E0", d=-1000, hp=0))
        a1[8]["f"], a1[8]["q"] = 1, 105
        stale = {**t.ev(0, "fight1", hp=10), "q": 106, "f": 0}
        a1.insert(9, stale)
        a2 = t.attempt(200, 2, hp1=60)
        full = self.log(a0, a1, a2)
        clean = self.log(t.attempt(200, 2, hp1=60))
        tl = self.timeline("ENCOUNTER.X")
        rows = measured.measured(full, tl, run={"char": "IRONCLAD"})
        self.assertEqual(rows, measured.measured(clean, tl, run={"char": "IRONCLAD"}))
        self.assertLess(rows[0]["removed"], 1000)

    def test_an_untagged_event_in_the_second_of_two_completed_fights_is_kept(self):
        t = _events()
        second = t.moved(t.killing_fight(), 100, 1)
        for e in second:
            if e["k"] == "hp" and e["a"].get("c") == "E0":
                del e["f"]  # the mod sent no tag; the event sits in fight 1
        full = handler.clean_event_log(self.log(t.moved(t.killing_fight(), 0, 0), second))
        keyed = self.log(t.moved(t.killing_fight(), 0, 0), t.moved(t.killing_fight(), 100, 1))
        tl = self.timeline("ENCOUNTER.X", "ENCOUNTER.X")
        rows = measured.measured(full, tl, run={"char": "IRONCLAD"})
        self.assertEqual(rows, measured.measured(keyed, tl, run={"char": "IRONCLAD"}))
        self.assertEqual(rows[1]["removed"], 10)

    def test_the_same_encounter_on_two_floors_with_a_restart_on_the_second(self):
        t = _events()
        full = self.log(t.attempt(0, 0, hp1=70), t.attempt(100, 1, finish=False), [t.restart(200, 1, 1)],
                        t.attempt(201, 2, number=2, hp1=60))
        clean = self.log(t.attempt(0, 0, hp1=70), t.attempt(201, 1, hp1=60))  # numbered as if no retry happened
        tl = self.timeline("ENCOUNTER.X", "ENCOUNTER.X")
        rows = measured.measured(full, tl)
        self.assertEqual([r["floor"] for r in rows], [1, 2])
        self.assertEqual(rows, measured.measured(clean, tl))

    def test_a_final_attempt_that_ends_in_death_is_kept_and_the_abandoned_one_is_not(self):
        t = _events()
        death = [t.ev(300, "hit", by="E0", t="P", total=99, blk=0, unb=99, ovk=0),
                 t.ev(301, "hp", c="P", d=-80, hp=0), t.ev(302, "die", c="P", stop=False)]
        full = self.log(t.attempt(0, 0, finish=False, hp1=10), [t.restart(100, 0, 1)],
                        t.attempt(101, 1, number=2, finish=False), death)
        clean = self.log(t.attempt(101, 1, number=2, finish=False), death)
        tl = self.timeline("ENCOUNTER.X")
        rows = measured.measured(full, tl)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows, measured.measured(clean, tl))

    def test_a_restart_with_no_retry_leaves_no_public_row(self):
        t = _events()
        full = self.log(t.attempt(0, 0, hp1=70), t.attempt(100, 1, enc="ENCOUNTER.Y", finish=False),
                        [t.restart(200, 1, 1)])
        tl = self.timeline("ENCOUNTER.X", "ENCOUNTER.Y")
        rows = measured.measured(full, tl)
        self.assertEqual([r["floor"] for r in rows], [1])
        self.assertEqual(rows, measured.measured(self.log(t.attempt(0, 0, hp1=70)), tl))

    def test_the_run_records_and_showcase_peaks_ignore_abandoned_attempts(self):
        import records
        import showcase
        t = _events()
        big = [{**e, "a": {**e["a"], "total": 500, "unb": 500, "ovk": 5}} if e["k"] == "hit" and e["a"].get("by") == "P"
               else e for e in t.attempt(0, 0, finish=False)]
        full = self.log(big, [t.restart(100, 0, 1)], t.attempt(101, 1, number=2))
        clean = self.log(t.attempt(101, 0))  # numbered as if no retry happened
        self.assertEqual(showcase.turn_peaks(full), showcase.turn_peaks(clean))
        got, want = records.records(full, 0), records.records(clean, 0)
        self.assertEqual(got, want)

    def test_what_only_an_abandoned_attempt_recorded_adds_no_field_to_the_public_row(self):
        t = _events()
        tl = self.timeline("ENCOUNTER.X")
        run_doc = {"char": "IRONCLAD"}
        abandoned = t.attempt(0, 0, finish=False)
        abandoned.append({"q": 90, "f": 0, "t": 1, "k": "action0", "a": {}})   # energy gain was recorded here only
        abandoned[0]["a"]["support"] = 1                                       # and so was support
        full = self.log(abandoned, [t.restart(100, 0, 1)], t.attempt(101, 1, number=2))
        clean = self.log(t.attempt(101, 0))
        rows = measured.measured(full, tl, run=run_doc)
        self.assertEqual(rows, measured.measured(clean, tl, run=run_doc))
        self.assertNotIn("gained", rows[0])
        self.assertNotIn("resourceTurns", rows[0])
        self.assertNotIn("playBySlot", rows[0])

    def test_a_field_the_final_attempt_recorded_is_still_published(self):
        t = _events()
        tl = self.timeline("ENCOUNTER.X")
        final = t.attempt(101, 1, number=2)
        final.append({"q": 190, "f": 1, "t": 1, "k": "action0", "a": {}})
        full = self.log(t.attempt(0, 0, finish=False), [t.restart(100, 0, 1)], final)
        (row,) = measured.measured(full, tl, run={"char": "IRONCLAD"})
        self.assertIn("gained", row)

    def test_the_published_fight_index_is_the_one_a_run_without_a_retry_has(self):
        import records
        t = _events()
        first = t.attempt(0, 0, hp1=70)
        full = self.log(first, t.attempt(100, 1, finish=False), [t.restart(200, 1, 1)], t.attempt(201, 2, number=2))
        clean = self.log(first, t.attempt(201, 1))
        got, want = records.records(full, 0), records.records(clean, 0)
        self.assertEqual(got, want)
        fights = {v["fight"] for v in got.values() if isinstance(v, dict) and "fight" in v}
        self.assertTrue(fights, "the fixture must publish a fight index")
        self.assertLessEqual(fights, {0, 1})


@unittest.skipUnless(LOCAL, "no logged runs with their runs here: sync telemetry_raw and gamma_raw")
class ParityWithTheLocalExport(unittest.TestCase):
    def test_card_table_matches_the_report(self):
        import build_measured_cards
        import telemetry_report as tr
        table = build_measured_cards.build(json.loads(CARDS.read_text(encoding="utf-8")))
        self.assertEqual(table["costs"], tr.card_costs())
        self.assertEqual(set(table["junk"]), set(tr.dt.JUNK))

    def test_floors_match_export_measured(self):
        import export_measured as em
        import telemetry_report as tr
        costs = tr.card_costs()
        for sid, ts, log, raw in LOCAL:
            with self.subTest(ts=ts):
                parsed = run.parse_run_data(raw, steam_id=sid, fallback_ts=ts)
                expected = []
                for fight, node in tr.align(tr.dt.eligible_fights(tr.dt.derive(log, {})["fights"]), parsed.get("timeline") or []):
                    if fight["turns"]:
                        row = {"floor": node["floor"] + 1}
                        row.update({k: round(v, 2) if isinstance(v, float) else v
                                    for k, v in em.floor_numbers(fight, costs).items()})
                        expected.append(row)
                got = measured.measured(handler.clean_event_log(log), parsed["timeline"])
                self.assertTrue(got)
                self.assertEqual([{k: v for k, v in row.items()
                                   if k not in ("playBySlot", "supportBySlot", "debuffsBySlot")}
                                  for row in got], expected)

    def test_an_upload_carries_them_on_the_run(self):
        sid, ts, log, raw = LOCAL[0]
        line = json.dumps({**raw, "telemetry": log}).encode()
        with handler.Spool() as spool:
            good, rejected, _, _ = handler.spool_upload(gzip.compress(line), sid, spool)
            (month,) = spool.months()
            (parsed,) = spool.runs(month)
        self.assertEqual((good, rejected), (1, 0))
        self.assertEqual(parsed["measured"], measured.measured(handler.clean_event_log(log), parsed["timeline"], run=parsed))


@unittest.skipUnless(LOCAL, "no logged runs with their runs here: sync telemetry_raw and gamma_raw")
class Backfill(unittest.TestCase):
    def test_a_stored_run_gets_numbers_from_its_stored_log(self):
        import tempfile
        import rebuild_profiles
        sid, ts, log, raw = LOCAL[0]
        parsed = run.parse_run_data(raw, steam_id=sid, fallback_ts=ts)
        with tempfile.TemporaryDirectory() as tmp:
            store = handler.DirStore(tmp)
            handler.save_profile(store, sid, None, None, "Tester", [parsed], {}, 1_800_000_000.0)
            store.put(handler.telemetry_key(sid, ts), handler._pack(handler.clean_event_log(log)), {}, None)
            slug = handler._unpack(store.get(handler.id_key(sid))[0])["slug"]

            dry = rebuild_profiles.rederive_measured(store, sid, slug, dry_run=True)
            self.assertEqual((dry["runs"], dry["added"]), (1, 1))
            month = handler.month_key(slug, handler.month_of(ts))
            self.assertNotIn("measured", handler._unpack(store.get(month)[0])["runs"][0])

            done = rebuild_profiles.rederive_measured(store, sid, slug)
            self.assertEqual(done["added"], 1)
            (stored,) = handler._unpack(store.get(month)[0])["runs"]
            self.assertEqual(stored["measured"], measured.measured(handler.clean_event_log(log), parsed["timeline"], run=parsed))
            self.assertEqual({k: v for k, v in stored.items() if k != "measured"}, json.loads(json.dumps(parsed)))

            again = rebuild_profiles.rederive_measured(store, sid, slug)
            self.assertEqual((again["runs"], again["added"]), (0, 0))


class DerivationVersionGuard(unittest.TestCase):
    """What a published run holds comes from reading its event log. When that reading changes, the
    deploy must read every stored log again, or a month already published keeps what the older
    reading wrote (an abandoned attempt's numbers, for one). That is the version in handler.py,
    and this fails loudly the moment the reading's text moves without it."""

    FILES = ("tools/power_curve/derive_telemetry.py", "tools/power_curve/fight_hp.py", "tools/power_curve/kept.py",
             "infra/lambda/ingest/measured.py",
             "infra/lambda/ingest/records.py", "tools/power_curve/concoct_checked.json")
    # A run.PARSER_VERSION bump also rebuilds records and measured rows, from the raw uploads; 33 does that here,
    # so the version stays 5 (moving it would re-read every stored log).
    # The co-op split of damage with no dealer (fight_hp.owners) moved the hash under 5 too: it must ship with a parser
    # bump that rebuilds everything from raw uploads in the same release.
    # Parser 36 rebuilds records from raw uploads for every upload with a fight log (scope "line_contains telemetry"); only records change, and records need a log.
    # Parser 37 (Concoct's Poison goes to who played Concoct) rebuilds from raw uploads every upload whose log holds
    # Concoct's power (scope "line_contains POWER.CONCOCT_POWER"); no other log reads differently, so the version stays 5.
    # The same unshipped parser 37 gates that credit on the game versions in concoct_checked.json. Listing or unlisting a
    # version later needs its own parser bump with that scope (line_contains "POWER.CONCOCT_POWER").
    # Parser 38 (turns_taken picks between two finished fights for one floor) has an "all" scope, so the version stays 5.
    # Parser 39 (the HP the player went in with picks between two such fights) has an "all" scope too, so it stays 5.
    # measured(withheld_floors=) only reports which floors were withheld: no row, record or cut reads differently.
    # Parser 40 (unsettled fights, "arrived" over a log that misses damage) rebuilds from raw uploads every upload with a
    # fight log (scope "line_contains telemetry", the only uploads with rows), so the version stays 5.
    # The max HP cut ahead of a fight excusing a gap (measured.damage_short) shows "arrived" differently in 6 of 1834
    # stored runs with logs against b7718eb, all covered by parser 40's rebuild, so the version stays 5. Counted with:
    # python tools/arrived_diff.py D:/SlayMyStats/patch-v2/live-data b7718eb
    PINNED_AT = (5, "58789b00a57872c0e0c08573555edff319a6143f74511c24da9e8855d8351914")  # (DERIVATION_VERSION, hash of those files, line endings normalised)

    def digest(self):
        import hashlib
        h = hashlib.sha256()
        for name in self.FILES:
            h.update((REPO / name).read_bytes().replace(b"\r\n", b"\n"))
        return h.hexdigest()

    def test_the_reading_and_its_version_move_together(self):
        self.assertEqual(
            (handler.DERIVATION_VERSION, self.digest()), self.PINNED_AT,
            "The text of derive_telemetry.py, fight_hp.py, kept.py, measured.py, records.py or concoct_checked.json changed. If what a run publishes "
            "can differ, bump DERIVATION_VERSION in handler.py (the deploy then re-derives every run's "
            "numbers and records from its stored log), unless the same change bumps run.PARSER_VERSION with an "
            "\"all\" scope, which rebuilds them from the raw uploads; either way put the new pair in PINNED_AT.")


class PerBuildTable(unittest.TestCase):
    """Card costs and junk come from the run's own game build; a build with no data is unknown_build and its rows
    leave out what needs the data, flagged, never read from another build's."""
    BUNDLE = {"costs": {}, "junk": [], "builds": {"v1.0.0": "k"},
              "tables": {"k": {"costs": {"CARD.A": 2}, "junk": ["CARD.J"]}}}

    def setUp(self):
        self._old = measured._cards
        measured._cards = self.BUNDLE

    def tearDown(self):
        measured._cards = self._old

    def rows(self, build):
        events = [{"k": k, "a": a, "t": 1, "f": 0} for k, a in
                  [("fight0", {"enc": "ENCOUNTER.X"}), ("turn0", {}),
                   ("hp", {"c": "enemy", "enemy": True, "d": -10}), ("fight1", {})]]
        return _measured({"v": 3, "log": events}, [{"floor": 1, "turns": 1, "enc": "ENCOUNTER.X"}], build=build)

    def test_known_build_resolves(self):
        self.assertEqual(measured.card_table("v1.0.0")[1], "exact")
        (row,) = self.rows("v1.0.0")
        self.assertIn("listPrice", row)
        self.assertIn("junk", row)
        self.assertNotIn("unknownBuild", row)

    def test_unmatched_build_is_unknown_and_excluded(self):
        for build in ("v0.9.0", None, "UNKNOWN"):
            self.assertEqual(measured.card_table(build), (None, "unknown_build"))
        (row,) = self.rows("v0.9.0")
        self.assertTrue(row["unknownBuild"])
        self.assertNotIn("listPrice", row)
        self.assertNotIn("junk", row)
        self.assertIn("draw", row)   # what needs no card data is still there


class WithoutALog(unittest.TestCase):
    def test_nothing_to_read_is_no_rows(self):
        self.assertEqual(measured.measured(None, []), [])
        self.assertEqual(measured.measured({"v": 2, "fights": []}, []), [])
        self.assertEqual(measured.measured({"v": 3, "log": []}, []), [])


if __name__ == "__main__":
    unittest.main()
