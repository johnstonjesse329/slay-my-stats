VERDICT: don't sign off

1. **Regression — [js/partners.js:523](</E:/GitHub repos/smst-wt-extras/js/partners.js:523>):** Terminal claims match encounter ID without identifying the occurrence. Fighting the same encounter twice, winning first and dying second, marks the first unknown: lethal rate becomes **100% instead of 50%**, with a false disagreement.

2. **Remaining — [js/partners.js:552](</E:/GitHub repos/smst-wt-extras/js/partners.js:552>):** Abandoned boss visits are excluded from Final bosses but included in Most lethal fights. Opus’s inconsistent “Fought” counts remain for this case.

3. **Remaining — [js/partners.js:67](</E:/GitHub repos/smst-wt-extras/js/partners.js:67>):** “Not counted…” still has no recorded owner approval. “Show all N fights” is approved.

Suites pass: Partners **49**, DuckDB **12**, infra **573 run / 5 skipped**, styles OK. Worktree clean.