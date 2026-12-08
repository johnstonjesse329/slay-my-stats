# mod-nobars round 2 fixes (Requester, 2026-12-08), commit 658ca3d on reward-nobars

Full diff against base gamma 53f1551: mod-nobars-r2.diff (this folder).

| Finding | Outcome |
|---|---|
| Opus 2: Brain Leech pick-one grid kept white outlines | fixed: pickOne flag through Offer/NoteOpen/Judge; grid sets it from _prefs.MaxSelect == 1 (CardGridAdvicePatch.cs:55-57); combat model call untouched |
| Opus 1 / Sol 1: red on no-bar pick-one screens | open owner call; behind PickMarks.RedOnNoBarRewards = true |
| Opus 5 / Sol 2: wiring untested, states missing | fixed: pure PickMarks.OutlineName(...) holds the whole decision; Shown maps name to colour; Probe OutlineNameTest, 326 checks over every PickState, 0/1/2/3 bars, pickOne true/false, red cases |
| Opus 4: "passed" printed before new checks | fixed: checks run above the summary line |
| Opus 3 / Sol 5: doc comment splice | fixed |
| Opus 9: TUNING.md unreleased block | fixed; rev 19 kept (unreleased), history hash 15fe9b4f46da |
| Opus 8: replay wording | fixed: "rules green" (Probe/Replay.cs 273, 297-301; ShopScreenTest.cs 158) |
| Opus 6 / Sol 4: scope wording | packet scope: every pick-one screen with no suggestion (incl. combat rewards when the model is silent); ordinary shop inventory and 2+ pick grids keep outlines |

Evidence: Release build 0 errors; probe advice, adviceid, help, shop exit 0, 0 FAIL lines.
Known gaps: probe replay not run (needs data-file args); not run in the game; Judged itself can't be built in the probe (Godot), so the flag-carry check is on OutlineName.
