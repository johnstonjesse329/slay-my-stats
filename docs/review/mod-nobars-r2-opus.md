VERDICT: don't sign off

Opus reviewer, round 2, 2026-12-08. Code: smst-mod-wt-rewardnobars at 658ca3d. Written before reading mod-nobars-r2-sol.md and mod-nobars-terra.md.

What I ran, in a throwaway `git archive 658ca3d` copy (deleted afterwards):
- `dotnet build Probe/Probe.csproj -c Release`: 0 errors.
- `SlayMyStatsProbe advice`: exit 0, "Advice self-test passed.", exactly 326 `ok   outline` lines, 0 FAIL.
- `SlayMyStatsProbe adviceid`: "advice identity: all passed".
- Mutation 1: Shown passes `false` instead of `judged.PickOne`, and the grid passes `pickOne: false`. `advice` still exit 0 with all 326 outline checks ok. Only `adviceid` failed, and only because a fingerprinted file changed.
- Mutation 2: `RedOnNoBarRewards = false`. `advice` exit 1 with 54 FAIL lines.
- `SlayMyStatsProbe replay` (args below): exit 0.

Round-1 findings, checked:

| Round 1 (Opus) | Status at 658ca3d |
|---|---|
| Brain Leech pick-one grid still outlined | Fixed in code (CardGridAdvicePatch.cs:56). The read is right for today's game but fails silently (finding 3). |
| Red outline is an owner call | Correctly left open. The switch can't be flipped without breaking the tests (finding 2). |
| Doc comment spliced into another | Fixed (PickMarks.cs:253-275). |
| "passed" printed before the new checks run | Fixed (Probe/Advice.cs:2216-2217). |
| Wiring untested | **Not fixed** (finding 1). The decision moved into a pure function and that function is tested, but the wiring is not. |
| Packet understates scope | Fixed in the fix table and the board brief, but the packet itself is still round 1 (finding 4). |
| TUNING.md unreleased block | Fixed (TUNING.md:23-28). |
| Replay wording | Fixed (Probe/Replay.cs:273, 297-301; ShopScreenTest.cs:158). |

## Findings

1. **Wiring still untested; the 326 checks cannot see a broken Shown/Judged wiring.** Blocker. Files: SlayMyStatsCode/CardAdvicePatch.cs:63, 146, 235, 299, 360, 369; CardGridAdvicePatch.cs:56-57; Probe/Advice.cs:140.
   - Evidence: Probe/Probe.csproj compiles PickMarks.cs but not CardAdvicePatch.cs or CardGridAdvicePatch.cs, which need Godot. So no probe check can reach `Judged.PickOne`, Judge's `pickOne`, Shown's argument or the grid's read. I confirmed it by mutation: with `false` hard-coded in Shown and in the grid's Offer call, `advice` still passes all 326 outline checks.
   - The only thing that noticed the mutation was `adviceid`, which fails on any edit to a fingerprinted file until the rev is bumped. It detects changes, not wrong behaviour.
   - The check at Advice.cs:140 is named "dropping the pick-one flag would fail". It only shows that OutlineName reacts to its own argument, not that the flag reaches it. The name claims more than the check does.
   - There is still no triggered output for the owner's own screen (Crystal Sphere or any event card reward, or Brain Leech) at rev 19. The owner's steering asks for real evidence, not inspection.
   - Fix, in two parts:
     - Run it once in the game. Open one event card reward with no suggestion and confirm no white outline, the tip text unchanged and the help-log entry showing `mark` null at rules 19. If you can reach Brain Leech's grid, check it too.
     - Leave a lasting guard. Log the pick-one flag on each help-log card and grid entry (for example `"pick1":true`). Add a probe check, for example in `help`, that fails when any entry at rev 19 or later with `pick1` true and no `call` has a `"yellow"` mark. That check reads real output, so a dropped flag fails loudly the next time a log is checked.

2. **`RedOnNoBarRewards` can't be flipped without failing 54 checks, and its false branch is never tested.** Should fix. Files: SlayMyStatsCode/PickMarks.cs:253-255, 266; Probe/Advice.cs:133-139; TUNING.md:26.
   - Evidence: setting the const to false makes `advice` exit 1 with 54 FAIL lines, for example "FAIL outline red Plain, pickOne=True: never suggested is red with or without a suggestion".
   - The checks at Advice.cs:135-137 assert "red" for pickOne=true and no suggestion whatever the switch says. Only line 139 is conditional.
   - The doc says "false takes them off there ... with no other change", and TUNING.md calls it "the one switch". Neither is true: the owner's ruling, if it is "no red", also means rewriting the tests. The `RedOnNoBarRewards || ...` branch that removes red has no test of its own, because a const can only ever take one path.
   - Fix: make the switch a parameter of the decision, `OutlineName(..., bool redOnNoBar = RedOnNoBarRewards)`. Test both values:
     - on: red on a pick-one screen with no suggestion
     - off: none there, while red stays on a shop, on a 2+ grid and with a suggestion
   - Keep the default-value checks conditional on the const.

3. **The grid's MaxSelect read gives 0, with no error, if the field or property is ever renamed.** Should fix. File: SlayMyStatsCode/CardGridAdvicePatch.cs:56.
   - Evidence that it is correct today, from the decompile `pck_recover_full/src/Core`:
     - `NSimpleCardSelectScreen._prefs` is a private `CardSelectorPrefs` field (NSimpleCardSelectScreen.cs:35), set in `Create` before the screen enters the tree (:56, :71).
     - `CardSelectorPrefs.MaxSelect` is a public get-only auto-property (CardSelectorPrefs.cs:29).
     - Brain Leech builds its prefs with count 1 (Models/Events/BrainLeech.cs:67-71).
     - The other `FromSimpleGridForRewards` callers are all 2+ or 0..n: Room Full of Cheese 2 (RoomFullOfCheese.cs:42), Blitz Neow 3 (BlitzRunModel.cs:40), Sealed Deck 10 (SealedDeck.cs:32) and Sea Glass 0..list.Count (SeaGlass.cs:89).
   - The risk: Harmony's `Traverse.Property(...).GetValue<int>()` returns `default(int)`, which is 0, when the member is missing. So `pickOne` silently becomes false and Brain Leech gets its white outlines back, with nothing logged. That is a silent fallback, the kind of problem the owner wants a loud guard for. `tools/check_patches.py` checks only patch parameters, not Traverse names.
   - Fix: `CardSelectorPrefs prefs = AccessTools.FieldRefAccess<NSimpleCardSelectScreen, CardSelectorPrefs>("_prefs")(__instance); bool pickOne = prefs.MaxSelect == 1;`. This throws if the field is renamed (caught and logged by the existing try/catch), and the compiler checks `MaxSelect`. Alternatively, extend check_patches.py to check the Traverse field and property names against sts2.dll.

4. **The proof packet is still round 1.** Should fix. File: smst-wt-board/docs/review/mod-nobars-proof.md.
   - Evidence: the packet still names a063469 and describes "RulesMark(state, reward)" and "Shops/grids (reward false) unchanged". It still lists the caller audit as "Not audited" and cites the 6 round-1 checks.
   - The scope rewrite claimed for Opus 6 / Sol 4 exists only in the fix table and the board's brief.
   - Fix: bring the packet up to 658ca3d:
     - the pick-one rule and the grid read
     - Sol's caller audit
     - the 326 checks, with what they do not cover (finding 1)
     - the replay result below
     - the remaining gaps

5. **New callers default to keeping the outlines.** Nit. Files: SlayMyStatsCode/CardAdvicePatch.cs:92 (`bool PickOne = false`) and :357 (`bool pickOne = false` on Offer).
   - A new pick-one screen that forgets the argument silently gets the shop's white outlines. That is the exact bug the owner reported.
   - Fix: make `pickOne` a required parameter of Offer, as it already is on NoteOpen, and pass it explicitly from ShopAdvicePatch.cs:52.
   - Also, the name `RedOnNoBarRewards` now covers pick-one grids too. Consider `RedOnNoBarPickOne`.

6. **Test-coverage and tidiness gaps.** Nit. File: Probe/Advice.cs:111-144, 2218.
   - No case covers a Skip suggestion (`Suggestion.Card == -1`), which should glow no card even at 3 bars.
   - No case puts a 3-bar suggestion on a red card (red should win over green).
   - A stray blank line was added before `return` at 2218.

## The grid MaxSelect read

Correct for the current decompile (finding 3 has the evidence): Brain Leech is the only 1-pick new-card grid, and the 2+ grids keep their outlines. The only weakness is that a renamed member fails silently (finding 3).

## Probe replay: it runs

The arguments are listed in Probe/Program.cs:50:

```
SlayMyStatsProbe replay data/advice.json \
  "E:/GitHub repos/slay-my-stats/local_data/op_replay/in/synergy.json" \
  "E:/GitHub repos/slay-my-stats/local_data/op_replay/in/card_data.json" \
  "E:/GitHub repos/slay-my-stats/local_data/op_replay/in/pack.json.gz" \
  <scratch>/replay.tsv \
  "E:/GitHub repos/slay-my-stats/local_data/op_replay/runs_recent" \
  --picks "%APPDATA%/SlayTheSpire2/SlayMyStats/cache/picks.json.gz"
```

- Result at 658ca3d: exit 0 in about 34 s.
  - 3793 run files, 91 rated OP, 1292 combat reward screens.
  - "Rules and pick agree: 482 of 1292 (37%)". The new wording shows ("A rules-green card: 339 of 803").
  - "Suggestions: 1292 screens".
- Replay covers only combat rewards (Replay.cs:33), and every one of those 1292 screens carried a suggestion. So replay can't exercise this change's path (pick-one with no suggestion) at all. "Replay not run" is a false gap: it runs, but proves nothing about this change. Drop it from the known gaps and say why.
- The cache `synergy.*.json` is gzipped, so use op_replay/in/synergy.json, not the cache file.

## Reconcile with Sol, round 2 (Opus reviewer, 2026-12-08)

- **Sol 1 (blocker: red still unresolved): disagree on the severity, agree it is open.** Red is an owner call, already listed under "Owner calls (open)" in review-board.md. The code keeps today's red behind one switch, so the reviewers shouldn't block on a decision that belongs to the owner. It blocks sign-off only until the owner rules. Once the ruling is in, finding 2 above (Sol 3) is what makes flipping the switch safe.
- **Sol 2 (should fix: behavioural coverage incomplete): agree, but I rate it a blocker.** Same issue as my finding 1. My mutation run shows it concretely: hard-coding `false` in Shown and in the grid's Offer call left all 326 outline checks passing. The round-1 "wiring untested" finding is marked fixed in r2-fixes.md but isn't. Sol's in-game list (Crystal Sphere, Brain Leech, shop and a 2+ grid still outlined, toggle-off, reroll) is a good smoke set. I'd add the help-log `pick1` guard from my finding 1 so the check outlives one manual run.
- **Sol 3 (should fix: tests contradict the red switch): agree.** Same as my finding 2. My mutation run confirms 54 FAIL lines with the switch off.
- **Sol 4 (nit: packet stale): agree on the substance, I rate it should fix.** Same as my finding 4. The fix table says the scope issue (Opus 6 / Sol 4) was fixed in the packet, but the packet the board links to still describes round 1.
- **New from me, not in Sol's file:**
  - finding 3: the MaxSelect read gives 0 silently if renamed
  - finding 5: `pickOne` defaults to false on Offer and Judged
  - finding 6: no test for a Skip suggestion or for red over green
  - Replay does run (args above). It covers only combat rewards, and every one of the 1292 screens had a suggestion, so it can't test this change. Sol's "No ... replay was run" and the requester's known gap both need that reason added.
