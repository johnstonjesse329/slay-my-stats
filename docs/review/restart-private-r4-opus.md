VERDICT: don't sign off

(Opus reviewer, extra round, 2026-12-09, at 248ed92; saved by the requester.)
1. Critical, derive_telemetry.py:236-242 + measured.py:462-463: removing drop_unfinished lets derive() read legacy unfinished attempts' events before marking them; cross-fight state (pets, vuln, tainted/vulnerable...) leaks into later fights. No-restart identity vs e6924a0 over 972 local logs: records/turn_peaks/check 0 diffs, but derived fights differ in 11 logs and measured() differs in 2 real no-restart logs (one row: removed 250->0, overkill fields dropped). Same class for restart-marked attempts. Fix: public readers derive from events minus every abandoned attempt; guard test + identity check over derived fights to 0 diffs.
2. OK: the four guard-removal results in r4-fixes reproduce.
3. Low: identity check must compare derived fights, not only published outputs.
Not reviewed: handler.py telemetry-write move (Sol r4 #2 verified it).
