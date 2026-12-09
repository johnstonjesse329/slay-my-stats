# restart-private round 5 fixes (owner-approved, final fix round)

Fixes for `restart-private-r4-sol.md` #1, #3 and `restart-private-r4-opus.md` #1, #3. DERIVATION_VERSION stays 1 (never deployed).

1. Class fix (Critical). `derive_telemetry.public_log(log)` returns the log with every abandoned or unmarked-unfinished attempt removed, from its fight0 through its end/restart marker (`public_events()`, which classifies on the whole ordered log with `attempt_marks()`). The published fight index shifts only for restart-marked attempts; unmarked legacy attempts keep Gamma's raw index. Every public reader now derives from that projection, never from the raw log with a filter after: `measured.measured()` (also `party_fights` and the support/energy checks), `telemetry_report.load_logs` default (the raw log only under `keep_abandoned=True`, private study), and through it `fight_demand.logged_pools`. `records()` and `turn_peaks()` already read `public_events()` directly (no derive). The post-derive `eligible_fights` / `abandoned` checks stay as guards (dead in practice). `load_logs` now returns `abandoned: []` for the public load (the attempt is never read); the private load keeps all attempts.
2. Deploy (High). `rebuild_held_runs` fails with `BackfillFailed` (deploy exits 1, no Gamma OK stamp, marker unmoved) when the log-reading backfill is pending or unknowable and did not complete: the marker cannot be read (AccessDenied etc., not NoSuchKey), the inputs cannot be read, or the raw reparse fails while the log pass is pending. A final guard fails a pending backfill that never ran. A reparse failure with no log pass pending still only warns, as before.

## Identity check against e6924a0

`git archive` of e6924a0 and of this tree, each run with its own `clean_event_log`, over every local v3 telemetry log under `local_data` (858 logs, 0 unreadable). Compared: derived fights (all fields except the new attempt/abandoned/left_turn/left_hp/withheld), `measured()` (timeline built from each log's finished fights), `records()` slots 0/1, `turn_peaks()` no slot/0/1, `check()`.

| category | logs | differences |
| --- | --- | --- |
| derived fights | 858 | 0 |
| measured() | 858 | 0 |
| records slot 0 | 858 | 0 |
| records slot 1 | 858 | 0 |
| turn_peaks no slot | 858 | 0 |
| turn_peaks slot 0 | 858 | 0 |
| turn_peaks slot 1 | 858 | 0 |
| check() | 858 | 0 |

(The r4 reviewer's 11 derived-fight and 2 measured differences are gone.)

## Tests and guard removal

- `PublicLogProjection` (test_derive_telemetry): Sol's 9,999-HP E0 probe, a malformed snapshot, a Vulnerable debuff in an abandoned restart-marked attempt, and a no-attempt log, each compared with the same log with the attempt removed by hand. `AbandonedAttemptsStayPrivate` (test_measured): the same probe plus a bad snapshot through `measured()`.
- `ProfileRebuildGuard` (test_deploy): unreadable marker, failed reparse with the log pass pending, unreadable inputs (each through `main()`: exit 1, no stamp, no marker), and a reparse failure with no log pass pending still warns.
- Guard removal (each removed temporarily, restored): `public_log` returning the raw log fails 3 of the 4 derive tests (pet, malformed snapshot, Vulnerable); `measured()` deriving the raw log errors the new measured test and fails the older final-attempt test; the deploy except-branch disabled fails the 3 deploy tests above.
