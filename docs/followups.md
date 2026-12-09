# Follow-ups (running list)

Rules: [review-board.md, Loop rules](review-board.md). Add Medium and Low findings here, and Critical/High ones that a change dropped instead of fixing. Close items with a reason (fixed in `<commit>`, duplicate of TD-n, disproven, declined); never delete them. An overdue item goes to the owner once.

| ID | Level | Source | Opened | Item and evidence | Status | Next look |
|---|---|---|---|---|---|---|
| TD-1 | Medium | restart-private, packet known gaps | 2026-12-09 | `telemetry_db.py` (worktree smst-wt-deck-diagnostics) doesn't write `attempt`/`abandoned`; `tools/run_db.py` fills defaults and warns. | open | 2026-12-16 |
| TD-2 | Medium | restart-private r2, Opus 5 | 2026-12-09 | Most break-the-guard probes for the new filters never ran (public flags, `drop_unfinished`, records/showcase `public_events`, index shift, `unreceived` resets, `fight_demand`, `_keep_telemetry`, marker identity, deploy step). Only `eligible_fights` in `measured()` was shown to bite (6 tests fail). | open, before restart-private goes to prod | 2026-12-09 |
| TD-3 | Low | restart-private r2, Opus 1 | 2026-12-09 | A legacy unmarked unfinished attempt still leaves a gap in the published `fight` index (same as before the change; kept for byte-identity with gamma). | open | 2026-12-23 |
| TD-4 | Low | restart-private r2 fixes, known gaps | 2026-12-09 | Study scripts that open telemetry files themselves, outside `telemetry_report.load_logs`, weren't searched for abandoned-attempt double counting (private only). | open | 2026-12-23 |
| TD-5 | High | restart-private r3, Sol 6 | 2026-12-09 | A deploy that runs the full raw re-parse (parser bump) can overwrite a month an upload just wrote, before the summary conflict is detected (`handler.py:2360`). Pre-existing; restart-private's derivation-only deploy doesn't trigger it. Fix: condition month writes/deletes on the snapshot read, recompute on conflict. | open | 2026-12-16 |
| TD-6 | Medium | restart-private r3, Sol 7 | 2026-12-09 | The measured backfill subprocess has no deadline, and rollout doesn't refresh showcase/OP artifacts (gamma has no nightly benchmark; refresh by hand after the restart-private deploy). | open | 2026-12-16 |
| TD-7 | Medium | restart-private r3, Opus | 2026-12-09 | Break-the-guard probes not reached: both `unreceived` resets removed together; `tools/deploy.py` derivation-only branch and marker-not-moving-on-failure. | open | 2026-12-16 |
| TD-8 | Low | restart-private r5, Opus 1 | 2026-12-09 | No real upload with a `restart` event has been through the new code; the restart path rests on synthetic tests. Run the identity/leak check on the first real upload that has one. | open | 2026-12-16 |
