VERDICT: don't sign off

- **Blocking — DuckDB rebuild:** [tools/run_db.py:324](<E:/GitHub repos/smst-wt-groups/tools/run_db.py:324>) compares `asc < 8`. Keeping NULL as revision 4 specifies will raise a `TypeError`. Set the derived tier to NULL when ascension is unknown and test the rebuild.

- **Should fix — difficulty-dependent readings:** [js/run-detail.js:4220](<E:/GitHub repos/smst-wt-groups/js/run-detail.js:4220>) coerces null to the low-ascension tier, affecting fight comparisons and ratings; [js/render-helpers.js:468](<E:/GitHub repos/smst-wt-groups/js/render-helpers.js:468>) does the same for comparison pools. Skip difficulty-dependent estimates when ascension is unknown, and exclude unknown runs from tier-specific pools.

- **Should fix — detail header:** [js/run-detail.js:747](<E:/GitHub repos/smst-wt-groups/js/run-detail.js:747>) renders `Anull` independently of the run-list labels covered by revision 5. Omit the level there too; test the detail view.