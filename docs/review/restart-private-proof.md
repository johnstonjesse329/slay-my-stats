# restart-private: abandoned fight attempts stay out of everything public

**Change:** site branch `restart-attempts-private` (f50e64b, 28c3725), merged onto origin/gamma in `ship-restart-private` (merge b7617da, then gamma e6924a0 merged in). Diff to review: `git diff e6924a0 HEAD` (10 files: infra/lambda/ingest/{handler,measured,records,showcase}.py, infra/tests/{test_ingest,test_measured}.py, tools/power_curve/{derive_telemetry,test_derive_telemetry}.py, tools/run_db.py, tools/test_run_db.py).

**Owner request:** 2026-12-07, fight restarts "are recorded for study, never on public profiles/pages/files" (memory feedback_fight_restarts_private). 2026-12-09: "Yes, ship it" (gamma, then prod).

**Problem:** mod v0.0.13-test.7+ logs a `restart` event when the player quits a fight and replays it. derive() opened a fight per fight0 and ignored `restart`, so an abandoned attempt became an extra unclosed fight: public `measured` rows (users/<slug>/YYYY-MM.json.gz, rendered by js/run-detail.js) could take its numbers, records/showcase peaks could too, and run_db double-counted. Ingest `_drop_abandoned_fights` also stripped unfinished attempts from the stored private copy, losing the study data.

**Claim:**
- derive() marks abandoned attempts (`attempt_marks`, `eligible_fights`, `public_events`) and closes them so later events cannot attach; a final attempt that ends in death is kept.
- measured.py, records.py, showcase.py read only eligible fights / public events.
- run_db: tel_fights gains attempt/abandoned; play rates exclude abandoned.
- Private telemetry copy keeps restart-closed attempts (legacy unmarked unfinished attempts still dropped).
- Guard: `AbandonedAttemptsStayPrivate` (test_measured.py) compares full vs clean logs and checks the public row keys against an allowlist (`ROW_KEYS`); merge added gamma's newer `turnPeakBySlot`, `cardsGivenBySlot` to it.

**Evidence (2026-12-09, merged tree):** infra tests 667 OK (5 skipped: need local event logs); tools/power_curve 290 OK (1 skipped); tools.test_run_db 14 OK; check_docs 0 problems. Plan reviewed by Terra 2026-12-07 (logbook).

**Known gaps:** telemetry_db.py (worktree smst-wt-deck-diagnostics) doesn't write attempt/abandoned; run_db fills defaults and warns. Not checked: whether the mod's help/maps counters in the .run block include an abandoned attempt. No real upload with a restart event has been through this code yet.
