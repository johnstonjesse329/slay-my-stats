"""The data bucket's lifecycle rules and size alarm: rebuildable files keep one day of old
versions, player data keeps thirty, and only upload results, rejected-run notes and the digest's
sent-email copies expire while current."""
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(Path(__file__).resolve().parent), str(REPO / "infra" / "lambda" / "ingest"), str(REPO)]

from test_secrets_not_in_lambda_env import synth_templates  # noqa: E402
from slay_my_stats import slay_my_stats_stack as stack  # noqa: E402

DIGEST_SENT = "analytics/health/digest-sent/"
ONE_DAY = ("users/_stats", "cache/benchmark-uploads", "cache/pick-screens", "rebuild-tmp/")


class DataBucketLifecycle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.templates = synth_templates()

    def rules(self, label):
        buckets = [r["Properties"] for r in self.templates[label]["Resources"].values()
                   if r["Type"] == "AWS::S3::Bucket"
                   and any(x.get("Prefix") == "users/_uploads/"
                           for x in r["Properties"].get("LifecycleConfiguration", {}).get("Rules", []))]
        self.assertEqual(len(buckets), 1)
        return buckets[0]["LifecycleConfiguration"]["Rules"]

    def test_rebuildable_prefixes_keep_old_versions_one_day(self):
        by_prefix = {r["Prefix"]: r for r in self.rules("prod")}
        for prefix in ONE_DAY:
            self.assertEqual(by_prefix[prefix]["NoncurrentVersionExpiration"]["NoncurrentDays"], 1, prefix)
        self.assertTrue(by_prefix["rebuild-tmp/"].get("ExpiredObjectDeleteMarker"))

    def test_the_analytics_rule_still_clears_delete_markers(self):
        rule = {r["Prefix"]: r for r in self.rules("prod")}["analytics/"]
        self.assertTrue(rule.get("ExpiredObjectDeleteMarker"))

    def test_the_keys_the_code_writes_sit_under_a_one_day_prefix(self):
        import benchmark
        import handler
        for key in (handler.STATS_KEY, handler.ACTS_KEY, benchmark.UPLOAD_CACHE_KEY,
                    benchmark.PICK_SCREENS_KEY, handler.STATS_TMP_PREFIX):
            self.assertTrue(key.startswith(ONE_DAY), key)

    def test_player_and_source_data_keep_thirty_days(self):
        by_prefix = {r["Prefix"]: r for r in self.rules("prod")}
        for prefix in ("users/", "mod/", "ids/", "coop/", "limits/", "analytics/", "raw/",
                       "cache/", "telemetry/", "builds/"):
            self.assertEqual(by_prefix[prefix]["NoncurrentVersionExpiration"]["NoncurrentDays"], 30, prefix)

    def test_only_upload_results_reject_notes_and_digest_copies_expire_while_current(self):
        current = [r["Prefix"] for r in self.rules("prod") if "ExpirationInDays" in r]
        self.assertEqual(current, ["users/_uploads/", "analytics/snapshots/rejects/", DIGEST_SENT])

    def test_current_objects_expire_only_under_three_prefixes_in_every_stage(self):
        import rejects
        self.assertEqual(rejects.PREFIX, "analytics/snapshots/rejects/")
        self.assertTrue(rejects.PREFIX.endswith("/"))
        import health
        self.assertEqual(health.DIGEST_SENT_PREFIX, DIGEST_SENT)
        self.assertTrue(health.DIGEST_SENT_PREFIX.endswith("/"))
        checked = []
        for label, template in self.templates.items():
            # Found by logical ID, not by its rules, so a changed prefix cannot hide the bucket.
            buckets = [r["Properties"] for k, r in template["Resources"].items()
                       if r["Type"] == "AWS::S3::Bucket" and k.startswith("DataBucket")]
            if not buckets:
                continue
            self.assertEqual(len(buckets), 1, label)
            checked.append(label)
            prefixes = []
            for rule in buckets[0]["LifecycleConfiguration"]["Rules"]:
                if "ExpirationInDays" not in rule and "ExpirationDate" not in rule:
                    continue
                self.assertTrue(rule.get("Prefix"),
                                f"{label}: a rule with no Prefix expires every current object: {rule}")
                for key in ("Filter", "TagFilters", "ObjectSizeGreaterThan", "ObjectSizeLessThan"):
                    self.assertNotIn(key, rule, f"{label}: unexpected {key} on an expiring rule: {rule}")
                prefixes.append(rule["Prefix"])
            self.assertEqual(sorted(prefixes), sorted(["users/_uploads/", rejects.PREFIX, health.DIGEST_SENT_PREFIX]), label)
        self.assertIn("prod", checked)
        self.assertIn("gamma", checked)

    def test_reject_notes_expire(self):
        import rejects
        by_prefix = {r["Prefix"]: r for r in self.rules("prod")}
        rule = by_prefix[rejects.PREFIX]
        self.assertEqual((rule["ExpirationInDays"], rule["NoncurrentVersionExpiration"]["NoncurrentDays"]), (7, 1))

    def test_digest_copies_expire_and_nothing_else_of_health_does(self):
        import health
        self.assertEqual(health.DIGEST_SENT_PREFIX, DIGEST_SENT)
        rule = {r["Prefix"]: r for r in self.rules("prod")}[DIGEST_SENT]
        self.assertEqual((rule["ExpirationInDays"], rule["NoncurrentVersionExpiration"]["NoncurrentDays"]), (7, 1))
        for key in (health.DIGEST_KEY, health.REBUILD_KEY):
            self.assertFalse(key.startswith(DIGEST_SENT), key)

    def test_every_prod_rule_has_the_expected_noncurrent_days(self):
        rules = self.rules("prod")
        prefixes = [r["Prefix"] for r in rules]
        self.assertEqual(len(prefixes), len(set(prefixes)))
        self.assertEqual(len(rules), 17)
        self.assertIn("users/_uploads/", prefixes)
        expected = dict.fromkeys(ONE_DAY, 1)
        expected.update(dict.fromkeys(("users/", "mod/", "ids/", "coop/", "limits/", "analytics/",
                                       "raw/", "cache/", "telemetry/", "builds/"), 30))
        expected["analytics/snapshots/rejects/"] = 1
        expected[DIGEST_SENT] = 1
        actual = {r["Prefix"]: r["NoncurrentVersionExpiration"]["NoncurrentDays"]
                  for r in rules if "NoncurrentVersionExpiration" in r}
        self.assertEqual(actual, expected)

    def test_every_rule_is_enabled(self):
        for rule in self.rules("prod"):
            self.assertEqual(rule["Status"], "Enabled", rule["Prefix"])

    def test_upload_results_expire_after_seven_days(self):
        by_prefix = {r["Prefix"]: r for r in self.rules("prod")}
        self.assertEqual(by_prefix["users/_uploads/"]["ExpirationInDays"], 7)

    def test_prod_size_alarm_is_three_gib(self):
        self.assertEqual(stack.DATA_BUCKET_ALARM_BYTES, 3 * 2**30)
        alarms = [r["Properties"] for k, r in self.templates["prod"]["Resources"].items()
                  if k.startswith("DataBucketSizeAlarm")]
        self.assertEqual(len(alarms), 1)
        self.assertEqual(alarms[0]["Threshold"], 3 * 2**30)


if __name__ == "__main__":
    unittest.main()
