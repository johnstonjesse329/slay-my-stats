# restart-private round 6 fixes

Sol r5 #1 (Critical) and Low #3 fixed.

- `public_events()` keeps an event tagged with a fight id (`f`) only when the tag is the id of the fight it sits in. A mismatched event (a late event of an abandoned attempt landing inside a replay) is dropped from the public log and reported through `public_log()` as `projection_problems`, which `derive()` adds to `restart_problems` (so `check()` and the report show it). Events with no tag are unchanged.
- Low #3: `public_events()` also reports the classification pass's problems, so a restart before the first fight still warns in the report.
- Regressions (`infra/tests/test_measured.py`): Sol's two probes (an `hp` event, d=-1000, tagged with the abandoned fight inside the replay before a late restart marker: published `removed` stays 10; a malformed snapshot in the same place changes nothing and does not raise). Both fail with the tag check removed. Plus a restart-before-first-fight report test in `tools/power_curve/test_derive_telemetry.py`.
- `DerivationVersionGuard` pin updated; `DERIVATION_VERSION` stays 1.
- Identity vs e6924a0 over 972 local v3 logs (each tree's own clean_event_log): 0 differences in derived fights, measured, records 0/1, turn_peaks none/0/1, check.
