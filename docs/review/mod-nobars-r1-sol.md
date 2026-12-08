VERDICT: **don’t sign off** on the unqualified “no bars, no highlighting” ask. The evidence supports the narrower fix: **no positive rules outlines on reward screens without a suggestion**.

1. **`SlayMyStatsCode/CardAdvicePatch.cs:304` — Medium, requirement gap.**  
   `NeverSuggested` and `LateAllEnemy` return a red outline before the new reward check. An event reward containing such a card still highlights with no confidence bars. This behavior predates the change and matches the earlier red-warning policy, but the packet does not establish that the latest ask exempts red. **Fix:** suppress outlines before this branch when `Reward && Suggestion == null`, or explicitly establish red warnings as an accepted exception.

2. **`Probe/Advice.cs:2180` — Medium, insufficient behavioral coverage.**  
   The six assertions test `RulesMark`; they never exercise `Judged.Reward`, `Shown`, painting, or logging. They would pass with the reward flag disconnected and do not expose finding 1. `ThinStrong` and `Data` are also omitted. **Fix:** test the complete display decision across reward/shop/grid, all states, red exceptions, and suggestion confidence levels. Extract that decision into a pure function if Godot prevents testing `Shown`. Rate the known gaps: **helper-only testing: medium; no in-game run: medium**. A Crystal Sphere smoke test should verify outlines, unchanged tip text, logged marks, toggle-off, and reroll.

3. **`SlayMyStatsCode/CardAdvicePatch.cs:59,63,365,374` — Informational, caller audit completed.**  
   These are the complete production paths passing kind `"card"` or deriving `reward=true`:
   
   | Caller | Should lose positive rules outlines without a suggestion? |
   |---|---|
   | `Postfix → NoteOpen("card", …, true)` at line 59 | Yes; this fallback already logs without judging and paints nothing. |
   | `Postfix → Offer(…, "card", …)` at line 63 | Yes; this is the affected reward screen. |
   | `Offer → NoteOpen(…, reward: kind == "card")` at line 365 | Yes; logging receives the flag. |
   | `Offer → Judge(…, reward: kind == "card")` at line 374 | Yes; click-time painting receives the flag. |

   Tracing the available recovered game source shows this screen serves combat/tutorial rewards; Crystal Sphere, Trial, Brain Leech, Colorful Philosophers, and The Future of Potions; Dream Catcher, Glass Eye, Kaleidoscope, Lost Coffer, Orrery, Prayer Wheel, and White Star; The Hunt; Neow/Draft and Blitz starting rewards; and all eight Blitz merchant reward-pack entry types. **Each should lose positive fallback outlines when no suggestion exists.** Three-bar suggested picks retain green. Restored rewards follow the same path.

   Ordinary shop inventory (`ShopAdvicePatch.cs:40,52`) and new-card grids (`CardGridAdvicePatch.cs:35,55`) pass false and retain their existing outlines. Combat card-generation choices use `NChooseACardSelectionScreen`, outside this patch. **Fix:** add this audit to the packet; its unaudited-caller gap is closed by inspection, subject to the recovered source matching the deployed game.

4. **`SlayMyStatsCode/CardAdvicePatch.cs:63` — Low, evidence wording overstates shop preservation.**  
   “Shops unchanged” is accurate for ordinary inventory cards, but purchased Blitz reward packs open this reward screen and change behavior. That suppression is appropriate after buying the pack. **Fix:** say “ordinary shop inventory and grids unchanged,” and document purchased reward selections separately.

5. **`SlayMyStatsCode/PickMarks.cs:252` — Low, malformed XML documentation.**  
   `RulesMark` was inserted inside `Glows`’ existing `<summary>`, leaving nested/unbalanced documentation and splitting the original description. **Fix:** give each method its own complete summary.

Validation: Release mod build passed with zero warnings/errors; the existing probe’s `advice`, `adviceid`, `help`, and `shop` checks passed. Revision 19’s fingerprint matches the reviewed source. These checks support the implementation’s narrow behavior, but do not resolve findings 1–2.