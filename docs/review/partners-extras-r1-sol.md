VERDICT: don't sign off

1. **Blocker — [js/partners.js:455](</E:/GitHub repos/smst-wt-extras/js/partners.js:455>):** Ignores `hpKnown`. A probe with `hpAfter:0, hpKnown:false` produces a confirmed boss loss and 100% lethal rate. Require reliable HP presence; test actual parser output.

2. **Blocker — [run.py:344](</E:/GitHub repos/smst-wt-extras/run.py:344>):** An absent local seat inherits seat 0’s HP and gets `hpKnown:true`. Return false when the requested seat’s stats are absent.

3. **Blocker — [js/partners.js:521](</E:/GitHub repos/smst-wt-extras/js/partners.js:521>):** Conflicting end blocks can still produce a confirmed boss win when one copy shows later progress. Reproduced with explicit HP. Preserve per-copy terminal evidence and mark the implicated outcome unknown.

4. **Should fix — [js/partners.js:564](</E:/GitHub repos/smst-wt-extras/js/partners.js:564>):** Lethal sorting ignores the signed design’s rate tie-breaker. Reproduced 50% preceding 100% with equal deaths. Sort by deaths, then rate.

5. **Should fix — [js/partners.js:941](</E:/GitHub repos/smst-wt-extras/js/partners.js:941>):** The caption never explains that Rate excludes unknown outcomes. Add the required denominator explanation.

Burden judgments: **1 fails** on outcomes; ascension and A10 stage tests pass. **2 passes** neutrality. **3 passes** source/style checks and supplied screenshot inspection. **4 partially passes:** compatibility, guard retention and DuckDB work; HP presence fails. **5:** all requested checks pass—Partners 46, DuckDB 12, infra 572 run/5 skipped, styles OK. Hype/OP code is unchanged; the reported real-data comparison was not independently reproduced.

Known open: normal deployment **automatically rebuilds profiles and stats after smoke checks** when parser inputs change ([deploy.py:563](</E:/GitHub repos/smst-wt-extras/tools/deploy.py:563>)). Failures warn and retry next deploy. Gamma uses **its own bucket**, seeded with production copies; rebuilding Gamma does not modify production. Null model-ID normalization is acceptable, provided missing evidence stays unknown.

[Full review and recorded board result](</E:/GitHub repos/smst-wt-board/docs/review/partners-extras-r1-sol.md>). No owner decision needed; fix and re-review.