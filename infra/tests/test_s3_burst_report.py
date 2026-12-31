"""tools/s3_burst_report.py on a fake log bucket with real access-log line formats (no AWS).

    infra\\.venv\\Scripts\\python.exe -m unittest infra.tests.test_s3_burst_report

Covers: line parsing (quoted request URI, `-` fields, appended fields, malformed lines), the day window (midnight
boundary, delayed delivery, duplicates by request id), expired and empty days, listing pagination, the skewed
sample (large files read in full, scaling by listed bytes), the 404/403/other split, key-prefix and requester
naming, Cost Explorer (AccessDenied, unbilled days, tiers, the 25% warning) and the --yes gate.
"""
import datetime
import io
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "tools")]
import s3_burst_report as b  # noqa: E402

BUCKET, PREFIX = b.SITES["prod"]
ARN = "arn:aws:sts::123456789012:assumed-role/{}/session-1"  # secrets-ok: fake id
TODAY = datetime.date(2026, 12, 20)
# one download at a time: the cache's path check races with parallel writers on Windows temp folders
b.CACHE_WORKERS = 1


def line(when="19/Dec/2026:06:12:01 +0000", rid="R1", op="REST.GET.OBJECT", key="raw/7656/a.ndjson.gz", status="200",
         err="-", who=ARN.format("sms-claude"), ip="10.9.8.7"):
    uri = f'"GET /{key} HTTP/1.1"' if key != "-" else '"GET /?list-type=2 HTTP/1.1"'
    return (f'79a59df900b9 slay-my-stats-data [{when}] {ip} {who} {rid} {op} {key} {uri} {status} {err} '
            f'- 512 - 7 - "-" "aws-cli/2 md/Botocore#1" - hostidhostid SigV4 ECDHE-RSA TLSv1.2 header '
            f'slay-my-stats-data.s3.us-west-2.amazonaws.com TLSv1.2 - -')


class FakeS3:
    def __init__(self, objects, page=1000):
        self.objects, self.page, self.gets, self.lists = dict(objects), page, 0, 0

    def get_paginator(self, name):
        fake = self

        class P:
            def paginate(self, Bucket, Prefix):
                keys = sorted(k for k in fake.objects if k.startswith(Prefix))
                for i in range(0, max(1, len(keys)), fake.page):
                    fake.lists += 1
                    yield {"Contents": [{"Key": k, "ETag": f'"{len(fake.objects[k])}-{k}"', "Size": len(fake.objects[k])}
                                        for k in keys[i:i + fake.page]]}
        return P()

    def get_object(self, Bucket, Key):
        self.gets += 1

        class Body:
            def read(_):
                return self.objects[Key].encode()
        return {"Body": Body()}


class AccessDenied(Exception):
    response = {"Error": {"Code": "AccessDeniedException"}}


class FakeCE:
    def __init__(self, days=None, error=None):
        self.days, self.error, self.calls = days or {}, error, 0

    def get_cost_and_usage(self, **kw):
        self.calls += 1
        if self.error:
            raise self.error
        res = []
        for day, (t1, t2) in self.days.items():
            res.append({"TimePeriod": {"Start": day}, "Estimated": False, "Groups": [
                {"Keys": ["USW2-Requests-Tier1"], "Metrics": {"UnblendedCost": {"Amount": "0.01"}, "UsageQuantity": {"Amount": str(t1)}}},
                {"Keys": ["USW2-Requests-Tier2"], "Metrics": {"UnblendedCost": {"Amount": "0.02"}, "UsageQuantity": {"Amount": str(t2)}}}]})
        res.append({"TimePeriod": {"Start": "2026-12-20"}, "Groups": [], "Estimated": True})
        return {"ResultsByTime": res}


def logkey(stamp, i=0):
    return f"{PREFIX}{stamp}-{i:016X}"


def args(**kw):
    ns = dict(site="prod", day=None, since_first=False, full=False, yes=False, max_files=b.MAX_FILES, cost_explorer=True)
    ns.update(kw)
    return type("A", (), ns)()


def report(objects, ce=None, today=TODAY, page=1000, **kw):
    out = []
    with tempfile.TemporaryDirectory() as d:
        s3 = FakeS3(objects, page)
        code = b.run(args(**kw), s3, ce or FakeCE(), str(Path(d).resolve()), today, out=out.append)
    return code, "\n".join(out), s3


class Lines(unittest.TestCase):
    def test_real_format_and_dash_fields(self):
        r = b.parse_line(line(status="404", err="NoSuchKey"))
        self.assertEqual((r["op"], r["status"], r["error"], r["id"]), ("REST.GET.OBJECT", 404, "NoSuchKey", "R1"))
        self.assertEqual(r["when"], datetime.datetime(2026, 12, 19, 6, 12, 1, tzinfo=datetime.timezone.utc))
        r = b.parse_line(line(key="-", op="REST.GET.BUCKET", who="-", status="200"))
        self.assertEqual((r["key"], r["requester"]), ("-", "-"))
        self.assertNotIn("ip", r)

    def test_offset_time_is_converted_to_utc(self):
        r = b.parse_line(line(when="19/Dec/2026:23:30:00 -0600"))
        self.assertEqual(r["when"].date().isoformat(), "2026-12-20")

    def test_malformed(self):
        for bad in ("", "garbage", "a b [notatime] c d e f g h 200 -", line().replace("[", "").replace("]", "")):
            self.assertIsNone(b.parse_line(bad))

    def test_names(self):
        self.assertEqual(b.who(ARN.format("sms-claude")), "role sms-claude")
        self.assertEqual(b.who("-"), "anonymous (no requester)")
        self.assertEqual(b.who("svc:cloudfront.amazonaws.com"), "service cloudfront.amazonaws.com")
        self.assertEqual(b.who("AmazonS3"), "service AmazonS3")
        self.assertEqual(b.who("arn:aws:iam::123456789012:user/bob"), "user bob")  # secrets-ok: fake id
        self.assertEqual(b.who("a" * 64), "unknown (canonical user id)")

    def test_prefixes_collapse_ids(self):
        self.assertEqual(b.key_prefix("raw/76561198000000000/20261219T0600-abc.ndjson.gz"), "raw/<id>")  # secrets-ok: fake id
        self.assertEqual(b.key_prefix("telemetry/7656/x.gz"), "telemetry/<id>")
        self.assertEqual(b.key_prefix("users/some-player.json.gz"), "users/*")
        self.assertEqual(b.key_prefix("users/some-player/2026-12.json.gz"), "users/*/<date>.json.gz")
        self.assertEqual(b.key_prefix("users/_index.json.gz"), "users/_index.json.gz")
        self.assertEqual(b.key_prefix("ids/765611980000.json.gz"), "ids/*")
        self.assertEqual(b.key_prefix("-"), "(bucket-level request)")
        self.assertEqual(b.key_prefix("analytics/views/2026-12-19.json.gz"), "analytics/views/<date>.json.gz")

    def test_operation_classes(self):
        self.assertEqual(b.op_class("REST.GET.OBJECT"), b.CLASS_GET)
        self.assertEqual(b.op_class("REST.HEAD.OBJECT"), b.CLASS_GET)
        self.assertEqual(b.op_class("REST.GET.BUCKET"), b.CLASS_PUT)
        self.assertEqual(b.op_class("REST.PUT.OBJECT"), b.CLASS_PUT)
        self.assertEqual(b.op_class("REST.POST.BUCKET"), b.CLASS_PUT)
        self.assertEqual(b.op_class("REST.DELETE.OBJECT"), b.CLASS_FREE)
        self.assertEqual(b.op_class("S3.EXPIRE.OBJECT"), b.CLASS_FREE)


class Day(unittest.TestCase):
    def test_window_midnight_delay_and_duplicates(self):
        objs = {
            logkey("2026-12-19-23-59-59"): line(when="19/Dec/2026:23:59:58 +0000", rid="A") + "\n",
            # delivered after midnight, timestamped the 19th: counts; timestamped the 20th: does not
            logkey("2026-12-20-00-05-00"): line(when="19/Dec/2026:23:59:59 +0000", rid="B") + "\n"
            + line(when="20/Dec/2026:00:00:01 +0000", rid="C") + "\n",
            # the same request logged twice (a retry delivered in two files) counts once
            logkey("2026-12-20-01-10-00"): line(when="19/Dec/2026:23:59:58 +0000", rid="A") + "\n",
            # three hours later: outside the window
            logkey("2026-12-20-02-10-00"): line(when="19/Dec/2026:23:59:00 +0000", rid="D") + "\n",
            # malformed line is skipped and counted
            logkey("2026-12-19-10-00-00"): "garbage\n" + line(when="19/Dec/2026:10:00:00 +0000", rid="E") + "\n",
        }
        code, text, _ = report(objs, day=["2026-12-19"])
        self.assertEqual(code, 0)
        self.assertIn("Total requests: 3 ", text)
        self.assertIn("1 duplicate request ids, 1 malformed lines", text)
        self.assertNotIn("about", text.split("Total requests")[1].split("\n")[0])

    def test_expired_and_empty_days_are_not_zero(self):
        _, text, s3 = report({}, day=["2026-11-01", "2026-12-18"])
        self.assertEqual(text.count("no logs (expired or none delivered)"), 2)
        self.assertNotIn("Total requests", text)
        self.assertEqual(s3.lists, 3)   # the expired day is never even listed

    def test_not_found_split_and_stands_out(self):
        lines = [line(rid=f"N{i}", status="404", err="NoSuchKey", who=ARN.format("sms-claude"), key=f"telemetry/{i}/x.gz",
                      when="19/Dec/2026:06:00:00 +0000") for i in range(700)]
        lines += [line(rid="F1", status="403", err="AccessDenied"), line(rid="F2", status="500", err="InternalError"),
                  line(rid="O1", who="-", key="users/_index.json.gz")]
        _, text, _ = report({logkey("2026-12-19-06-30-00"): "\n".join(lines) + "\n"}, day=["2026-12-19"])
        self.assertIn("404 not found 700, 403 1, other 4xx/5xx 1", text)
        self.assertIn("anonymous (no requester) 1", text)
        self.assertIn("Observed: 100% of hour 06 UTC came from role sms-claude", text)
        self.assertIn("Possible cause (inference, not verified)", text)
        self.assertNotIn("10.9.8.7", text)

    def test_pagination(self):
        objs = {logkey("2026-12-19-05-00-00", i): line(rid=f"P{i}") + "\n" for i in range(25)}
        _, text, s3 = report(objs, page=10, day=["2026-12-19"])
        self.assertIn("Total requests: 25 ", text)
        self.assertGreaterEqual(s3.lists, 3)

    def test_skewed_sample_reads_big_files_whole_and_scales(self):
        objs = {}
        n = 0
        for hour in range(24):
            for i in range(120):
                n += 1
                objs[logkey(f"2026-12-19-{hour:02d}-00-00", i)] = line(rid=f"S{n}", when=f"19/Dec/2026:{hour:02d}:00:00 +0000") + "\n"
        big = "".join(line(rid=f"B{i}", when="19/Dec/2026:05:00:00 +0000", status="404", err="NoSuchKey") + "\n" for i in range(400))
        objs[logkey("2026-12-19-05-00-00", 999)] = big
        total = n + 400
        code, text, _ = report(objs, day=["2026-12-19"], max_files=300)
        self.assertEqual(code, 0)
        head = text.split("Total requests: ")[1].split("\n")[0]
        self.assertTrue(head.startswith("about "))
        value = int(head.split()[1].replace(",", ""))
        self.assertLess(abs(value - total) / total, 0.1)
        self.assertIn("read in full", head)
        self.assertIn("404 not found 400", text)       # the big file is exact
        # fixed seed: the same day gives the same sample
        _, text2, _ = report(objs, day=["2026-12-19"], max_files=300)
        self.assertEqual(text.split("Local cache")[0], text2.split("Local cache")[0])

    def test_full_reads_everything(self):
        objs = {logkey("2026-12-19-05-00-00", i): line(rid=f"P{i}") + "\n" for i in range(30)}
        _, text, s3 = report(objs, day=["2026-12-19"], max_files=5, full=True)
        self.assertIn("Total requests: 30 ", text)
        self.assertEqual(s3.gets, 30)

    def test_thin_sample_draws_no_conclusion(self):
        objs = {}
        for hour in range(24):
            for i in range(300):
                objs[logkey(f"2026-12-19-{hour:02d}-00-00", i)] = line(rid=f"{hour}-{i}", status="404", err="NoSuchKey",
                                                                      when=f"19/Dec/2026:{hour:02d}:00:00 +0000") + "\n"
        _, text, _ = report(objs, day=["2026-12-19"], max_files=100)
        self.assertIn("not drawn, the sample is too thin", text)
        self.assertNotIn("inference, not verified", text)


class CostExplorer(unittest.TestCase):
    OBJ = {logkey("2026-12-19-05-00-00"): "".join(line(rid=f"G{i}") + "\n" for i in range(100))}

    def test_access_denied_continues_with_logs(self):
        _, text, _ = report(self.OBJ, ce=FakeCE(error=AccessDenied()), day=["2026-12-19"])
        self.assertIn("ce:GetCostAndUsage", text)
        self.assertIn("Total requests: 100 ", text)
        self.assertIn("Cross-check: Cost Explorer has no figures", text)

    def test_unbilled_day_is_not_zero(self):
        _, text, _ = report(self.OBJ, ce=FakeCE({}), day=["2026-12-19"])
        self.assertIn("2026-12-19: not billed yet", text)
        self.assertNotIn("Tier2 (GET and others):     $0.0000", text)

    def test_one_call_and_account_wide_label(self):
        ce = FakeCE({"2026-12-19": (0, 100), "2026-12-18": (0, 100)})
        report(self.OBJ, ce=ce, day=["2026-12-19", "2026-12-18"])
        self.assertEqual(ce.calls, 1)
        _, text, _ = report(self.OBJ, ce=FakeCE({"2026-12-19": (0, 100)}), day=["2026-12-19"])
        self.assertIn("ACCOUNT-WIDE", text)

    def test_warning_over_25_percent_only(self):
        _, text, _ = report(self.OBJ, ce=FakeCE({"2026-12-19": (0, 500)}), day=["2026-12-19"])
        self.assertIn("WARNING: GET vs Tier2: logs say 100, Cost Explorer says 500", text)
        _, text, _ = report(self.OBJ, ce=FakeCE({"2026-12-19": (0, 110)}), day=["2026-12-19"])
        self.assertNotIn("WARNING", text)
        self.assertIn("Cross-check GET vs Tier2: logs 100, Cost Explorer 110", text)


class Gate(unittest.TestCase):
    OBJ = {logkey("2026-12-19-05-00-00", i): line(rid=f"P{i}") + "\n" for i in range(10)}

    def test_yes_required_above_the_limit(self):
        old = b.GATE_USD
        b.GATE_USD = 0.000001
        try:
            code, text, s3 = report(self.OBJ, day=["2026-12-19"])
            self.assertEqual(code, 2)
            self.assertIn("--yes", text)
            self.assertEqual(s3.gets, 0)
            code, text, s3 = report(self.OBJ, day=["2026-12-19"], yes=True)
            self.assertEqual(code, 0)
            self.assertIn("Total requests: 10 ", text)
        finally:
            b.GATE_USD = old

    def test_small_run_needs_no_yes(self):
        code, text, _ = report(self.OBJ, day=["2026-12-19"])
        self.assertEqual(code, 0)
        self.assertIn("This run's own request cost: about $0.0000", text)


class Days(unittest.TestCase):
    def test_default_and_since_first(self):
        self.assertEqual(b.chosen_days(args(), TODAY), ["2026-12-19"])
        self.assertEqual(b.chosen_days(args(since_first=True), TODAY)[0], "2026-12-01")
        self.assertEqual(len(b.chosen_days(args(since_first=True), TODAY)), 19)
        self.assertEqual(b.chosen_days(args(since_first=True), datetime.date(2026, 12, 1)), ["2026-11-30"])


if __name__ == "__main__":
    unittest.main()
