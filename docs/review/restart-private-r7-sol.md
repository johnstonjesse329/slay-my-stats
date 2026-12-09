VERDICT: don't sign off

1. **High, `tools/power_curve/derive_telemetry.py:192`** — Strict-ingest probe: abandon `f=1`, then finish a replay whose events omit `f`. Insert a late `hp(f=1,d=-1000)` during the replay. HEAD publishes `removed=1010`; baseline and the replay alone publish `10`. Fix: reject events tagged to a known earlier attempt even when the current `fight0` lacks a tag.

2. **Medium, `infra/lambda/ingest/handler.py:952`** — The original missing-`f` probe passes, but a second cleaning changes `None` to `0` and drops the hit. Preserve the missing key or retain `None` on subsequent passes.

3. **Pass, `tools/power_curve/derive_telemetry.py:286`** — The original stale-`fight1` probe passes. Ownership filters it before classification. Keep the restart exemption because a late marker’s tag identifies the attempt it closes.

4. **Low, `tools/power_curve/test_derive_telemetry.py:1132`** — Retagging corrects the fixture helper’s hardcoded `f=0`. The diff shows no evidence that the mod emits that mismatch for a legitimate death. Assert that the death survives public projection.