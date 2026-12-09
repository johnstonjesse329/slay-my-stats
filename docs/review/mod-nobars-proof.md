# Burden of proof: no outlines on card rewards without bars (mod, branch reward-nobars, a063469, off gamma 53f1551)

## Request (owner)
Screenshot: Crystal Sphere / Divination event "Choose a Card" (Cho Ready+, Ki Chant, Bow Smack), all three with the white outline, tip had synergy lines, no bars. Owner: "Why are these highlighted in a rewards screen? No bars, no highlighting for sure."

## Cause (from code and the help log)
- CardAdvicePatch.Judge: combat = reward && CurrentRoom is CombatRoom. The Crystal Sphere is an event room, so the model never runs and Suggestion is null.
- Shown(): with no suggestion it returns Outline(state) = white "Guess" for Need/PaysOff/ThinStrong/Strong/Data. This was meant for shops (owner, 2026-12-05).
- Help log run 1796765467: 4 card reward screens had no call; all 4 had marks (floor 21 x3: 2, 3 and 1 of 3 cards; floor 30: 3 of 3).

## Change
- Judged gets Reward (from Judge's reward param).
- New pure PickMarks.RulesMark(state, reward): null when reward, else "yellow" for those states. Outline/Mark in CardAdvicePatch use it.
- Red (NeverSuggested / LateAllEnemy) path untouched. Shops/grids (reward false) unchanged. Tip text unchanged.
- Advice rev 18 -> 19 (TUNING.md rule), history line added in AdviceIdentity.cs.

## Evidence
- Probe: advice (6 new checks: Strong/PaysOff/Need -> null on reward, "yellow" on shop), adviceid, help, shop: pass.
- Mod project builds (dotnet build Release).

## Known gaps
- The test calls RulesMark, not Shown (Shown needs Godot types); the wiring in Shown is by inspection.
- Not run in the game.
- Is every non-shop caller of Offer/NoteOpen with kind "card" a pick-one reward? (Neow, event card picks, etc.) Not audited.

---
## Round 2 state (Requester, 2026-12-08), commit 658ca3d; round 3 in progress
- Scope: every pick-one card screen with no suggestion, including combat rewards when the model is silent, event and relic rewards, Neow, Blitz packs, and the Brain Leech one-card grid (MaxSelect == 1). Shop inventory and grids that pick 2 or more keep the rules' white outlines.
- Caller audit: done by Sol r1 (reward picker callers) and Opus r2 (grid callers: Brain Leech 1, Cheese 2, Blitz Neow 3, Sealed Deck 10, Sea Glass 0..n).
- Decision: pure PickMarks.OutlineName; Shown maps the name to a colour. Red is behind RedOnNoBarRewards (open owner call).
- Probe replay: runs (1292 combat screens, exit 0) but every replayed screen had a suggestion, so it can't exercise this path.
- Open gaps: wiring not covered by the probe (round 3 adds a help-log pick1 guard); not checked in the game (needs the owner's OK to install); red owner call.
