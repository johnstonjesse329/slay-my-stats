# restart-private round 7 fixes

Sol r6 Critical and High fixed by one class fix: event ownership is decided once.

- `derive_telemetry.own_events()` is a single first pass over the q-ordered log. An event with an explicit int fight tag (`f`) that differs from the tag of the fight0 it sits in is foreign: it is left out and reported in `projection_problems`. An event with no tag is owned by the fight it sits in. `public_events()` runs it first, then classifies (`attempt_marks(events, owned=True)`) and projects on the owned events only, so a stale `fight1` can no longer mark a fight finished. `attempt_marks()` run on its own does the same pass itself.
- Interpretation: `restart` markers are exempt from the foreign check. They name their target by fight id and attempt, and a late marker is meant to land inside a later fight (r5/r6 behaviour); treating them as foreign would break that.
- `clean_event_log()` keeps a missing `f` as `None` (explicit values, 0 included, are unchanged), so an untagged event is no longer read as fight 0 (the High regression: `removed` 10 -> 0).
- Regressions (`infra/tests/test_measured.py`): Sol's two probes. The stale-fight1 test fails with the ownership check off; the untagged-event test (through the cleaner) fails with the `None` kept off. Both restored.
- `DerivationVersionGuard` pin updated; `DERIVATION_VERSION` stays 1.
- Identity vs e6924a0 over local v3 logs (each tree's own clean_event_log): 972 logs, 0 differences in derived fights, measured, records 0/1, turn_peaks none/0/1 and check (new tree exported without card_data.json, like the e6924a0 export, so junk counts match).
