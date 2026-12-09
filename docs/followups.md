# Follow-ups (running list)

Rules: [review-board.md, Loop rules](review-board.md). Add Medium and Low findings here, and Critical/High ones that a change dropped instead of fixing. Close items with a reason (fixed in `<commit>`, duplicate of FU-n, disproven, declined); never delete them. An overdue item goes to the owner once.

| ID | Level | Source | Opened | Item and evidence | Status | Next look |
|---|---|---|---|---|---|---|
| FU-1 | Medium | restart-private, packet known gaps | 2026-12-09 | `telemetry_db.py` (worktree smst-wt-deck-diagnostics) doesn't write `attempt`/`abandoned`; `tools/run_db.py` fills defaults and warns. | open | 2026-12-16 |
| FU-2 | Medium | restart-private r2, Opus 5 | 2026-12-09 | Most break-the-guard probes for the new filters never ran (public flags, `drop_unfinished`, records/showcase `public_events`, index shift, `unreceived` resets, `fight_demand`, `_keep_telemetry`, marker identity, deploy step). Only `eligible_fights` in `measured()` was shown to bite (6 tests fail). | open, before restart-private goes to prod | 2026-12-09 |
| FU-3 | Low | restart-private r2, Opus 1 | 2026-12-09 | A legacy unmarked unfinished attempt still leaves a gap in the published `fight` index (same as before the change; kept for byte-identity with gamma). | open | 2026-12-23 |
| FU-4 | Low | restart-private r2 fixes, known gaps | 2026-12-09 | Study scripts that open telemetry files themselves, outside `telemetry_report.load_logs`, weren't searched for abandoned-attempt double counting (private only). | open | 2026-12-23 |
