"""The mod's account of its own event log (logHealth), and what the site does when a log was cut off.

    infra\\.venv\\Scripts\\python.exe -m unittest infra.tests.test_log_health

Covers: the sanitizer (run._log_health), an `err` event passing the cleaner, the fights whose measured row is
withheld (measured.withheld_fights, through measured.measured and the ingest's _measured_rows), the owner-only
`logCut` note, and the aggregation of tools/log_health_report.py on in-memory runs (no AWS).
Needs game_builds/ in the checkout, like test_measured.
"""
import datetime
import gzip
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "infra" / "tests"), str(REPO), str(REPO / "infra" / "lambda" / "ingest"), str(REPO / "tools"),
                str(REPO / "tools" / "power_curve")]

import handler  # noqa: E402
import log_health_report as report  # noqa: E402
import measured  # noqa: E402
import records  # noqa: E402
import run  # noqa: E402
import test_derive_telemetry as t  # noqa: E402
from test_ingest import STEAM_ID, minimal_run  # noqa: E402

BUILD = "v0.114.0"


def timeline(*encs):
    return [{"floor": i, "turns": 1, "enc": enc} for i, enc in enumerate(encs)]


def log_of(*parts):
    return {"v": 3, "log": [e for part in parts for e in part]}


def three_fights(finish_last=True):
    return log_of(t.attempt(0, 0), t.attempt(100, 1, enc="ENCOUNTER.Y"),
                  t.attempt(200, 2, enc="ENCOUNTER.Z", finish=finish_last))


TL3 = timeline("ENCOUNTER.X", "ENCOUNTER.Y", "ENCOUNTER.Z")


def read(log, tl, health=None):
    cut = {}
    rows = measured.measured(log, tl, run={"build": BUILD, "logHealth": health} if health else {"build": BUILD},
                             build=BUILD, cut=cut)
    return [r["floor"] for r in rows], cut


class Sanitizer(unittest.TestCase):
    GOOD = {"v": 1, "events": 2210, "fightsStarted": 5, "fightsEnded": 5, "incompleteFights": [3], "lastFloor": 9,
            "hookFailures": {"CardDrawn": {"n": 2, "firstSeq": 1830, "lastSeq": 1904, "firstFloor": 7,
                                           "first": "NullReferenceException: Object reference not set"}},
            "ignoredPreview": {"UpgradeChanged": 20}, "skippedWhilePaused": 0, "recorderFatal": None,
            "truncated": False}

    def health(self, value):
        return run._log_health({"slay_my_stats_mod": {"logHealth": value}})

    def test_a_good_record_is_kept_and_its_text_made_safe(self):
        got = self.health(self.GOOD)
        self.assertEqual(got["incompleteFights"], [3])
        self.assertEqual(got["hookFailures"]["CardDrawn"]["n"], 2)
        self.assertEqual(got["hookFailures"]["CardDrawn"]["first"], "NullReferenceException__Object_reference_not_set")
        self.assertEqual(got["ignoredPreview"], {"UpgradeChanged": 20})
        self.assertIs(got["truncated"], False)
        self.assertNotIn("recorderFatal", got)
        self.assertTrue(handler.check_safe(got))  # the upload check refuses unsafe strings in a parsed run

    def test_it_lands_on_the_parsed_run_and_the_upload_is_not_rejected(self):
        raw = minimal_run(1700000002, slay_my_stats_mod={"version": "0.0.19", "logHealth": self.GOOD})
        self.assertEqual(run.parse_run_data(raw, steam_id=STEAM_ID)["logHealth"], run._log_health(raw))
        with handler.Spool() as spool:
            good, rejected, _, _ = handler.spool_upload(gzip.compress(json.dumps(raw).encode()), STEAM_ID, spool)
        self.assertEqual((good, rejected), (1, 0))
        self.assertNotIn("logHealth", run.parse_run_data(minimal_run(1700000002), steam_id=STEAM_ID))

    def test_malformed_input_is_dropped_never_an_error(self):
        for bad in (None, "x", 5, [], {}, {"v": 2, "events": 3}, {"v": 1}, {"v": 1, "unknown": 5},
                    {"v": 1, "events": "many", "incompleteFights": "3", "hookFailures": [1], "ignoredPreview": 4}):
            self.assertIsNone(self.health(bad), bad)
        self.assertIsNone(run._log_health({}))
        self.assertIsNone(run._log_health({"slay_my_stats_mod": "x"}))
        got = self.health({"v": 1, "events": True, "lastFloor": -4, "incompleteFights": [1, "a", None, 2.5, True, 7],
                           "hookFailures": {"A": "x", "B": {"n": "z"}, 5: {"n": 1}, "C": {"n": 3}},
                           "truncated": "yes", "recorderFatal": 12})
        self.assertEqual(got, {"v": 1, "lastFloor": 0, "incompleteFights": [1, 7], "hookFailures": {"C": {"n": 3}}})

    def test_oversized_input_is_capped(self):
        got = self.health({"v": 1, "events": 10 ** 18, "recorderFatal": "x" * 5000, "incompleteFights": list(range(500)),
                           "hookFailures": {f"H{i}": {"n": i, "first": "y" * 900} for i in range(100)},
                           "ignoredPreview": {f"K{i}": i for i in range(100)}})
        self.assertEqual(got["events"], 10 ** 9)
        self.assertEqual(len(got["recorderFatal"]), 80)
        self.assertEqual(len(got["incompleteFights"]), 50)
        self.assertEqual(len(got["hookFailures"]), 32)
        self.assertEqual(len(got["ignoredPreview"]), 32)
        self.assertTrue(all(len(h["first"]) == 80 for h in got["hookFailures"].values()))
        self.assertTrue(handler.check_safe(got))


class ErrEventPassesTheCleaner(unittest.TestCase):
    def test_an_err_event_is_kept_with_a_bounded_payload(self):
        err = t.ev(5, "err", hook="CardDrawn", type="NullReferenceException", msg="m" * 500, extra={"deep": "x" * 500})
        cleaned = handler.clean_event_log(log_of(t.fight(), [err]))
        (kept,) = [e for e in cleaned["log"] if e["k"] == "err"]
        self.assertEqual(kept["a"]["hook"], "CardDrawn")
        self.assertLessEqual(len(kept["a"]["msg"]), handler.TELEMETRY_MAX_NAME)
        self.assertLessEqual(len(kept["a"]["extra"]["deep"]), handler.TELEMETRY_MAX_NAME)


class WithheldFights(unittest.TestCase):
    def test_a_whole_log_has_every_row_and_no_note(self):
        self.assertEqual(read(three_fights(), TL3), ([1, 2, 3], {}))

    def test_a_fight_the_mods_health_lists_gets_no_row(self):
        health = {"v": 1, "incompleteFights": [1]}
        self.assertEqual(read(three_fights(), TL3, health), ([1, 3], {"floor": 2, "reason": "incomplete"}))

    def test_the_index_counts_fights_in_log_order_abandoned_attempts_included(self):
        # the quit attempt is fight 0 of the log; the finished attempt is 1 and the next fight 2
        full = log_of(t.attempt(0, 0, finish=False), [t.restart(100, 0, 1)], t.attempt(101, 1, number=2),
                      t.attempt(200, 2, enc="ENCOUNTER.Y"))
        tl = timeline("ENCOUNTER.X", "ENCOUNTER.Y")
        self.assertEqual(read(full, tl, {"v": 1, "incompleteFights": [2]}), ([1], {"floor": 2, "reason": "incomplete"}))
        self.assertEqual(read(full, tl, {"v": 1, "incompleteFights": [0]}), ([1, 2], {}))  # only an abandoned attempt

    def test_a_fight_with_an_err_event_gets_no_row(self):
        log = three_fights()
        log["log"].append({**t.ev(105, "err", hook="CardDrawn", type="NullReferenceException", msg="boom"), "f": 1})
        self.assertEqual(read(log, TL3), ([1, 3], {"floor": 2, "reason": "err"}))

    def test_an_open_last_fight_is_withheld_when_the_run_went_on_to_a_later_combat(self):
        # the log stops mid third fight, yet the timeline has a fourth combat: the log was cut off
        tl = timeline("ENCOUNTER.X", "ENCOUNTER.Y", "ENCOUNTER.Z", "ENCOUNTER.W")
        self.assertEqual(read(three_fights(finish_last=False), tl), ([1, 2], {"floor": 3, "reason": "open"}))

    def test_an_open_last_fight_is_kept_when_the_run_ended_in_it(self):
        # the player died or quit in the last combat: that open fight is the run's end, a legitimate row
        self.assertEqual(read(three_fights(finish_last=False), TL3), ([1, 2, 3], {}))

    def test_an_open_last_fight_after_the_last_combat_floor_of_a_longer_timeline_is_still_the_end(self):
        tl = TL3 + [{"floor": 3, "turns": 0, "enc": "", "type": "shop"}]  # a later non-combat floor is no combat
        self.assertEqual(read(three_fights(finish_last=False), tl), ([1, 2, 3], {}))

    def test_an_open_fight_followed_by_another_is_an_abandoned_attempt_not_a_cut(self):
        full = log_of(t.attempt(0, 0, finish=False), t.attempt(100, 1, enc="ENCOUNTER.Y"))
        self.assertEqual(read(full, timeline("ENCOUNTER.X", "ENCOUNTER.Y")), ([2], {}))

    def test_a_restarted_attempt_in_the_middle_of_the_log_is_not_a_cut(self):
        # an attempt quit without fight1, a restart marker, then the same fight again and the run goes on
        full = log_of(t.attempt(0, 0), t.attempt(100, 1, enc="ENCOUNTER.Y", finish=False), [t.restart(200, 1, 1)],
                      t.attempt(201, 2, enc="ENCOUNTER.Y", number=2), t.attempt(300, 3, enc="ENCOUNTER.Z"))
        tl = timeline("ENCOUNTER.X", "ENCOUNTER.Y", "ENCOUNTER.Z")
        self.assertEqual(read(full, tl), ([1, 2, 3], {}))

    def test_a_restart_marker_alone_after_an_open_attempt_leaves_no_row_and_no_note(self):
        full = log_of(t.attempt(0, 0), t.attempt(100, 1, enc="ENCOUNTER.Y", finish=False), [t.restart(200, 1, 1)])
        self.assertEqual(read(full, timeline("ENCOUNTER.X", "ENCOUNTER.Y", "ENCOUNTER.Z")), ([1], {}))

    def test_an_open_last_fight_the_timeline_has_no_combat_for_is_neither_a_row_nor_a_cut(self):
        # alignment finds no node for it: nothing to withhold and nothing to claim
        full = log_of(t.attempt(0, 0), t.attempt(100, 1, enc="ENCOUNTER.Q", finish=False))
        self.assertEqual(read(full, timeline("ENCOUNTER.X", "ENCOUNTER.Y")), ([1], {}))

    def test_a_cut_in_a_multiplayer_run_is_judged_the_same_way(self):
        parsed = {"timeline": timeline("ENCOUNTER.X", "ENCOUNTER.Y", "ENCOUNTER.Z", "ENCOUNTER.W"), "build": BUILD, "mp": True,
                  "party": ["IRONCLAD", "SILENT"]}
        cut = {}
        rows = handler._measured_rows(three_fights(finish_last=False), parsed, cut=cut)
        self.assertEqual(([r["floor"] for r in rows], cut), ([1, 2], {"floor": 3, "reason": "open"}))

    def test_the_note_names_the_first_withheld_floor(self):
        health = {"v": 1, "incompleteFights": [2, 0]}
        self.assertEqual(read(three_fights(), TL3, health), ([2], {"floor": 1, "reason": "incomplete"}))

    def test_one_function_decides_and_names_the_reason(self):
        raw = three_fights()["log"]
        fights = list(measured.party_fights(raw))
        self.assertEqual(measured.withheld_fights(raw, fights, {"incompleteFights": [0]}, True), {0: "incomplete"})
        self.assertEqual(measured.withheld_fights(raw, fights, None, True), {})
        shorter = [f[:-1] for f in fights]  # none ends with fight1
        self.assertEqual(measured.withheld_fights(raw, shorter, None, True), {0: "open", 100: "open"})  # the last is the run's end
        self.assertEqual(measured.withheld_fights(raw, shorter, None, False), {0: "open", 100: "open", 200: "open"})

    def test_ingest_stores_the_note_and_the_rest_of_the_rows(self):
        parsed = {"timeline": TL3, "build": BUILD, "logHealth": {"v": 1, "incompleteFights": [1]}}
        cut = {}
        rows = handler._measured_rows(three_fights(), parsed, cut=cut)
        self.assertEqual(([r["floor"] for r in rows], cut), ([1, 3], {"floor": 2, "reason": "incomplete"}))
        # strict (the re-read from a stored log) agrees
        self.assertEqual([r["floor"] for r in handler._measured_rows(three_fights(), parsed, strict=True)], [1, 3])


def fake_run(start, version, health=None, cut=None):
    return {"start": start, "version": version, "health": health, "cut": cut}


class Report(unittest.TestCase):
    RUNS = [
        fake_run(100, "0.0.18", None, "open"),
        fake_run(200, "0.0.18"),
        fake_run(300, "0.0.19", {"v": 1, "hookFailures": {"CardDrawn": {"n": 2, "first": "NullRef"}}, "truncated": True,
                                 "ignoredPreview": {"UpgradeChanged": 20}}),
        fake_run(400, "0.0.19", {"v": 1, "hookFailures": {"CardDrawn": {"n": 3}}, "incompleteFights": [1],
                                 "recorderFatal": "Boom", "ignoredPreview": {"UpgradeChanged": 5}}, "incomplete"),
        fake_run(500, "0.0.19", {"v": 1}),
        fake_run(600, "0.0.20", {"v": 1}),
    ]

    def test_aggregation_by_version(self):
        rep = report.aggregate(self.RUNS)
        self.assertEqual(list(rep["versions"]), ["0.0.18", "0.0.19", "0.0.20"])
        v = rep["versions"]["0.0.19"]
        self.assertEqual((v["runs"], v["withHealth"], v["hookFailureRuns"], v["recorderFatalRuns"],
                          v["incompleteRuns"], v["truncatedRuns"], v["cutRuns"]), (3, 3, 2, 1, 1, 1, 1))
        self.assertEqual(v["hooks"], {"CardDrawn": {"runs": 2, "n": 5, "sample": "NullRef"}})
        self.assertEqual(v["ignored"], {"UpgradeChanged": 25})
        old = rep["versions"]["0.0.18"]
        self.assertEqual((old["withHealth"], old["cutRuns"], old["cutReasons"]), (0, 1, {"open": 1}))

    def test_summary_line(self):
        self.assertEqual(report.summary_line(report.aggregate(self.RUNS)),
                         "SUMMARY: 6 runs, v0.0.19+: 4, hook failures: 2 runs, cut-off logs: 2 runs (1 at v0.0.19+)")
        old_only = report.aggregate(self.RUNS[:2])
        self.assertEqual(report.summary_line(old_only),
                         "SUMMARY: 2 runs, v0.0.19+: 0, hook failures: 0 runs, cut-off logs: 1 runs (all < v0.0.19)")

    def test_text_has_no_run_starts_unless_asked(self):
        rep = report.aggregate(self.RUNS)
        plain = report.render(rep)
        self.assertNotIn("run starts", plain)
        self.assertTrue(plain.splitlines()[-1].startswith("SUMMARY:"))
        self.assertIn("run starts", report.render(rep, show_runs=True))
        self.assertIn("1970-01-01", report.render(rep, show_runs=True))

    def test_explain_gives_the_facts_behind_a_cut_and_no_ids(self):
        tl = timeline("ENCOUNTER.X", "ENCOUNTER.Y", "ENCOUNTER.Z", "ENCOUNTER.W")
        why = report.explain_cut(handler.clean_event_log(three_fights(finish_last=False)), {"timeline": tl})
        (o,) = why["open"]
        self.assertEqual((why["mp"], why["fight0"], why["fight1"], why["restart"]), (False, 3, 2, 0))
        self.assertEqual((o["index"], o["laterFight0"], o["restartAfter"], o["combatsAfter"]), (2, False, False, 1))

    def test_analyse_run_uses_the_ingests_verdict_and_holds_no_steam_id(self):
        data = minimal_run(1700000002, slay_my_stats_mod={"version": "0.0.19", "logHealth": {"v": 1, "incompleteFights": [0]}})
        data["telemetry"] = three_fights()
        got = report.analyse_run(data, STEAM_ID)
        self.assertEqual((got["version"], got["start"]), ("0.0.19", 1700000002))
        self.assertNotIn(STEAM_ID, json.dumps(got))
        self.assertIsNone(report.analyse_run({"start_time": 5}, STEAM_ID))                 # not a mod run
        self.assertIsNone(report.analyse_run(data, STEAM_ID, cutoff=1700000003))           # started too long ago

    def test_collect_reads_recent_mod_uploads_through_a_fake_bucket(self):
        now = datetime.datetime(2026, 12, 18, tzinfo=datetime.timezone.utc)
        line = json.dumps(minimal_run(int(now.timestamp()) - 3600, slay_my_stats_mod={"version": "0.0.19"})).encode()
        old = json.dumps(minimal_run(int(now.timestamp()) - 90 * 86400, slay_my_stats_mod={"version": "0.0.10"})).encode()
        objects = {"raw/111/20261217T000000Z-aaaa.mod.ndjson.gz": gzip.compress(line + b"\n" + old + b"\n"),
                   "raw/111/20261217T000000Z-bbbb.mod.ndjson.gz": gzip.compress(line + b"\n"),   # the same run again
                   "raw/111/20261217T000000Z-cccc.ndjson.gz": gzip.compress(line),                # not a mod upload
                   "raw/111/20250101T000000Z-dddd.mod.ndjson.gz": gzip.compress(line)}            # too old a stamp

        gets = []

        class Paginator:
            def paginate(self, Bucket, Prefix):
                yield {"Contents": [{"Key": k, "ETag": f'"{i}"', "Size": len(v)}
                                    for i, (k, v) in enumerate(objects.items())]}

        class S3:
            def get_paginator(self, name):
                return Paginator()

            def get_object(self, Bucket, Key):
                gets.append(Key)
                return {"Body": io.BytesIO(objects[Key])}

        with tempfile.TemporaryDirectory() as tmp:
            def run_report():
                return report.collect(report.make_cache(S3(), "bucket", "prod", root=tmp), 14, now=now, workers=2)

            runs = run_report()
            self.assertEqual([(r["version"], r["health"], r["cut"]) for r in runs], [("0.0.19", None, None)])
            self.assertEqual(sorted(gets), sorted(k for k in objects if "-aaaa" in k or "-bbbb" in k))
            gets.clear()
            again = run_report()                     # a second run downloads nothing
            self.assertEqual(gets, [])
            self.assertEqual(again, runs)

    def test_main_prints_json_then_the_summary_and_returns_1_only_when_aws_fails(self):
        from unittest.mock import patch
        out = io.StringIO()
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, patch.object(report, "collect", return_value=self.RUNS), \
                patch("boto3.client"), redirect_stdout(out), patch("sys.stderr", err):
            self.assertEqual(report.main(["--site", "prod", "--days", "7", "--json"], cache_root=tmp), 0)
        text = out.getvalue()
        self.assertIn("s3 cache prod:", err.getvalue())
        self.assertNotIn("s3 cache", text)
        self.assertTrue(text.splitlines()[-1].startswith("SUMMARY:"))
        self.assertNotIn('"starts"', text)
        self.assertEqual(json.loads(text[:text.rindex("SUMMARY:")])["runs"], 6)
        with patch.object(report, "collect", side_effect=OSError("denied")), patch("boto3.client"), \
                redirect_stdout(io.StringIO()), patch("sys.stderr", io.StringIO()):
            self.assertEqual(report.main(["--site", "gamma", "--days", "7"], cache_root=tempfile.gettempdir()), 1)



class UnprovenFloor(unittest.TestCase):
    def test_a_floor_without_a_row_because_it_is_unproven_does_not_say_the_log_was_cut(self):
        real = measured.dt.unproven_fights
        measured.dt.unproven_fights = lambda fights, pairs, timeline: {id(fights[1])}
        try:
            self.assertEqual(read(three_fights(), TL3), ([1, 3], {}))
            # a real cut later in the same run is still noted
            floors, cut = read(three_fights(finish_last=False), TL3 + [{"floor": 3, "turns": 1, "enc": "ENCOUNTER.W"}])
            self.assertEqual((floors, cut.get("floor")), ([1], 3))
        finally:
            measured.dt.unproven_fights = real


class FinalLogReadsTheFloorsFight(unittest.TestCase):
    def test_the_files_turns_go_to_the_fight_that_started_at_the_files_hp(self):
        attempts = []
        for n, hp in enumerate((52, 60)):
            events = t.attempt(100 * n, n)
            events.insert(1, {"q": 100 * n + 0.5, "f": n, "t": 0, "k": "snap",
                              "a": {"why": "fight0", "creatures": [{"you": True, "hp": hp}]}})
            attempts += events
        real, given = measured.kept_log.kept, []
        measured.kept_log.kept = lambda fight, turns, incomplete: given.append(turns) or real(fight, turns, incomplete)
        try:
            measured.final_log(attempts, [{"floor": 0, "turns": 1, "hpBefore": 60, "enc": "ENCOUNTER.X"}])
        finally:
            measured.kept_log.kept = real
        self.assertEqual(given, [None, 1])


class OtherAttempts(unittest.TestCase):
    """Two finished fights for one floor: run records and rows read only the one the run file's turns name."""

    def two(self, turns, error=False):
        first, second = t.attempt(0, 0, hp1=71), t.attempt(100, 1)
        next(e for e in first if e["k"] == "hit")["a"].update(total=50, unb=50, card="A")   # the bigger hit is the first's
        next(e for e in second if e["k"] == "hit")["a"]["card"] = "A"
        second.insert(-1, {**next(e for e in second if e["k"] == "turn0"), "q": 125.5,
                           "a": {"turn": 2, "energy": 3}})
        if error:
            second.insert(-1, {"q": 125.7, "f": 1, "t": 2, "k": "err", "a": {}})
        tl = [{"floor": 0, "turns": turns, "enc": "ENCOUNTER.X"}]
        log = log_of(first, second)
        return records.records(log, 0, tl), read(log, tl)[0]

    def test_the_discarded_attempt_counts_toward_no_record(self):
        found, floors = self.two(2)
        self.assertEqual((found["largestHit"]["n"], floors), (9, [1]))

    def test_an_unplaced_attempt_leaves_the_records_it_could_beat_unknown(self):
        found, floors = self.two(7)
        self.assertEqual((found["largestHit"], floors), (None, []))

    def test_a_recorder_error_leaves_the_floor_unproven(self):
        found, floors = self.two(1, error=True)
        self.assertEqual(floors, [])

    def test_a_fight_the_mod_lists_as_incomplete_leaves_the_floor_unproven(self):
        first, second = t.attempt(0, 0), t.attempt(100, 1)
        second.insert(-1, {**next(e for e in second if e["k"] == "turn0"), "q": 125.5,
                           "a": {"turn": 2, "energy": 3}})
        tl = [{"floor": 0, "turns": 1, "enc": "ENCOUNTER.X"}]
        log, health = log_of(first, second), {"v": 1, "incompleteFights": [1]}
        self.assertEqual(read(log, tl)[0], [1])
        self.assertEqual(read(log, tl, health)[0], [])
        self.assertTrue(measured.read_final(log, tl, health).doubtful)


if __name__ == "__main__":
    unittest.main()
