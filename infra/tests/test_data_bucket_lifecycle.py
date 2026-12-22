"""The data bucket's lifecycle rules and size alarm: rebuildable files keep one day of old
versions, player data keeps thirty, and only upload results expire while current."""
import sys
import unittest
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent)]

from test_secrets_not_in_lambda_env import synth_templates  # noqa: E402
from slay_my_stats import slay_my_stats_stack as stack  # noqa: E402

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

    def test_player_and_source_data_keep_thirty_days(self):
        by_prefix = {r["Prefix"]: r for r in self.rules("prod")}
        for prefix in ("users/", "raw/", "telemetry/"):
            self.assertEqual(by_prefix[prefix]["NoncurrentVersionExpiration"]["NoncurrentDays"], 30, prefix)

    def test_only_upload_results_expire_while_current(self):
        current = [r["Prefix"] for r in self.rules("prod") if "ExpirationInDays" in r]
        self.assertEqual(current, ["users/_uploads/"])

    def test_prod_size_alarm_is_three_gib(self):
        self.assertEqual(stack.DATA_BUCKET_ALARM_BYTES, 3 * 2**30)
        alarms = [r["Properties"] for k, r in self.templates["prod"]["Resources"].items()
                  if k.startswith("DataBucketSizeAlarm")]
        self.assertEqual(len(alarms), 1)
        self.assertEqual(alarms[0]["Threshold"], 3 * 2**30)


if __name__ == "__main__":
    unittest.main()
