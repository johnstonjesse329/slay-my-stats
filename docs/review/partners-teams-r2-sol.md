VERDICT: don't sign off

1. **Blocker — Display names are inserted as HTML.** **js/partners.js:666**  
   **Evidence:** The one-player mod summary interpolates `names[...]` without escaping. A render probe produced `Only <em>Bob</em> has the mod` as actual markup. `clean_name` preserves HTML characters (`infra/lambda/ingest/handler.py:377`), so this creates a stored script-injection path.  
   **Fix:** Escape the name before interpolation, or insert the summary through `textContent`. Add a regression check using a name containing markup.

2. **Should fix — “Elites killed” counts the owner’s survival, not team kills.** **js/partners.js:176**  
   **Evidence:** `fights[].won` means that individual player survived (`run.py:443`). A probe with the owner dead and a teammate surviving the same elite returned **0 team kills**. Moving this number out of the player table has not made its calculation a team statistic.  
   **Fix:** Count each elite encounter once using the party’s outcome, including encounters won after the owner died.

3. **Should fix — Known zero totals become missing values (R2).** **js/partners.js:582**  
   **Evidence:** `partnersRecordCell({n:0,k:1},1)` returns `null`. The screenshots consequently show MiLwOrkZ’s recorded **0 flawless boss kills** as a dash. If every player has zero, the row becomes “Not recorded.” The new test explicitly enshrines this behavior (`tools/test_partners.py:243`).  
   **Fix:** Preserve zero totals and distinguish them from absent data; revise the test.

4. **Should fix — The mod-row cleanup deletes available records and miscounts coverage.** **js/partners.js:655**, **js/partners.js:660**  
   **Evidence:** When only one player has telemetry, all six mod metrics disappear without an expansion control. A render probe with recorded damage **88** confirmed that value was absent from the output. This conflicts with the standing “data stays” rule and does not satisfy round-1 Sol #7’s collapsible treatment. Also, coverage uses the maximum coverage of any single metric: two runs recording different metrics were reported as **1 of 2**, although both had telemetry.  
   **Fix:** Keep the compact summary, but provide a shared disclosure control for the available records. Calculate coverage from distinct qualifying runs, not `Math.max` across metric counts; describe recorded data rather than asserting who has the mod installed.

5. **Should fix — Round-1 Hype verification remains incomplete.** **js/partners.js:647**  
   **Evidence:** OP/Hype exclusivity is fixed, but the original **local 2 versus Gamma 0** discrepancy has no reconciliation using identical runs and benchmark inputs. The outcome list only demonstrates classification exclusivity. Rated-run coverage also remains absent: `[Hype, null, null]` displays **1** without revealing that only one of three runs was rated.  
   **Fix:** Reconcile the original discrepancy with matching inputs and report rated coverage per player, using the existing compact coverage pattern.

6. **Should fix — Desktop dead space remains (R1).** **js/partners.js:683**, **js/partners.js:420**  
   **Evidence:** In `r2-desk-team.png`, records occupy approximately **596px** and lineups **517px**, each inside a separate panel spanning almost the entire 1920px page. Narrowing the tables moved the unused space into their panels.  
   **Fix:** Place these panels beside one another when their contents fit, using the existing `.grid-2` layout, and stack them at narrower widths.

7. **Should fix — Typography still diverges from equivalent site components (R5).** **js/partners.js:404**, **js/partners.js:410**  
   **Evidence:** The Partners override forces panel headings to `--fs-sec` (**22px**); Overview’s `.chart-box h2` uses `--fs-lg` (**24px**, `dashboard.css:741`). Tile names use `--fs-fig` (**18px**), while Players’ `.rs-name` uses `--fs-lead` (**20px**, `site/players.css:512`). Passing the style checker proves token usage, not matching semantic levels.  
   **Fix:** Remove the competing panel-heading override and reuse the corresponding Players name styling.

8. **Should fix — Reordered copies trigger a false “Copies disagree” notice.** **js/partners.js:138**  
   **Evidence:** Matching copies with parties `[A,B]` and `[B,A]`, and correctly reversed seat mappings, produced the correct `[A,B]` lineup but `disagree:true`. The seat-frame fix recognizes that ordering can differ; the disagreement check still compares raw arrays.  
   **Fix:** Compare characters by mapped player identity and compare remaining party membership independently of array order.

9. **Nit — Empty favorites remain a large repeated section (R3); populated counts remain ambiguous.** **js/partners.js:556**, **js/partners.js:684**  
   **Evidence:** The seven-run group repeats “Not enough runs yet” four times, consuming substantial phone space. When cards qualify, their caption still starts with an unlabeled count and omits the shared-run denominator requested in Sol round-1 #8. The minimum sample and unavailable-Pick treatment are fixed.  
   **Fix:** Omit the panel when nobody qualifies, or use one compact empty state. Label qualifying counts with their run denominator.

10. **Nit — Duplicate “Partners” headings remain (R4).** **js/partners.js:518**, **js/partners.js:530**  
    **Evidence:** Both desktop and phone list screenshots show a “Partners” page heading followed by another “Partners” section heading at the same visual level.  
    **Fix:** Establish a distinct page/section hierarchy or remove the redundant heading.

Verification: reviewed commit **9484401**, the supplied diff, and all eight screenshots; did not read the round-2 Opus file. `python tools/test_partners.py` passed **26 tests**; `python tools/check_styles.py` passed.

Round-1 disposition: exact tile/default filtering, empty-result columns, unknown seats, copy seat frames, shared controls, slug encoding, state reset, and fastest-link wrapping are fixed. The supplied baseline screenshots show readable four-player lineups in portrait and landscape. Renderer-handler probes exercised expansion **8→9→8** and both selector directions successfully; deployed interaction evidence remains outstanding. Leader-mark finding Sol #4 is withdrawn under the owner’s binding rule; no comparative leader marks remain. The unresolved or partial round-1 items are covered above; retaining individual lineup results at small samples is acceptable and does not justify ranking or hiding them.