VERDICT: don't sign off

1. **Critical — `tools/power_curve/derive_telemetry.py:255`, round 2 item 1.** The original missing- and late-marker cases are fixed. A new probe sent unfinished X attempt 1 with a 1,000-damage hit, unfinished X attempt 2 carrying a late marker for attempt 1, then completed Z. Cutting attempt 2 erased both signals that kept attempt 1 private. The ingest record reader published `largestHit.n = 1000` from fight 0. Carry the original attempt classification through filtering and renumbering.

2. **Fixed — `tools/power_curve/derive_telemetry.py:374`, item 2.** Only the marker that closes the current fight clears its pending hit. A late marker for an older fight preserves the final-death damage.

3. **Fixed for the original case — `tools/power_curve/telemetry_report.py:134`, item 3.** The default loader excludes plain unfinished attempts. The probe in item 1 still made private X eligible for the report. Use the same corrected projection for both callers.

4. **Critical — `infra/lambda/ingest/handler.py:2129`, item 4.** ETag comparison fixes the shorter-write race. In an in-memory upload probe, exhausting telemetry conflicts returned `503` after writing a new month. Retrying returned `done` while the month remained absent from the public profile summary. Resolve telemetry contention before writing public state, or make retries complete interrupted publication.

5. **High — `tools/deploy.py:768`, item 5.** Derivation-only deploys skip raw reparse, and counted backfill failures withhold the rebuild marker. The deploy catches those failures after site publication, then can stamp Gamma OK and return success. Require successful privacy backfill before publishing or certifying the rollout.

6. **High — `tools/deploy.py:749`, item 5.** Mixed-input deploys still reach `handler.py:2360`, where a stale reparse can replace a month just written by an upload before the summary conflict is detected. Condition month writes and deletes on the snapshot read, then recompute on conflict.

7. **Medium — `tools/deploy.py:761`, item 5.** The measured subprocess still has no deadline, and rollout omits showcase and OP refresh. Bound the backfill and refresh those artifacts on both stages.

8. **Low — `tools/power_curve/derive_telemetry.py:281`, item 1.** Unmarked legacy retries retain Gamma’s raw fight index for byte compatibility. Keep that exception documented.