# Review board tuning: no stuck, endless or unchecked loops (Requester, 2026-12-08)

Owner: "What does our round table panel tuning look like? Avoid stuck, forever going, or unchecked progress traps."

## What went wrong today
- **Endless:**
  - partners-teams took 5 code rounds; partners-extras took 7 Terra design rounds and 3 code rounds.
  - Each round raised a new narrow finding, often on code the round did not change.
- **Stuck:** a finished Terra review sat unread for over an hour. It was started with a bare `&`, so no notice came.
- **Unchecked:**
  - The builder's first screenshots had obvious problems that I didn't check before review.
  - Copy approvals were asked piecemeal, and reviewers re-raised copy the owner had already approved.

## Proposed rules (for docs/review-board.md)
1. **Caps.**
   - **Terra:** 2 rounds on a plan.
   - **Sol and Opus:** 3 rounds on code.
   - **After the cap:**
     - The requester fixes the remaining blockers and records each one with its fix.
     - Everything else goes to a follow-up list on the board.
     - The owner sees that list in the gamma message.
2. **Scope after round 1.** Later rounds review only the new diff and earlier findings.
   - A new finding on unchanged code gates sign-off only if it is a blocker:
     - a wrong or guessed number,
     - a rule break (fun over competition, styling, copy), or
     - data loss.
   - Anything else is a follow-up.
3. **Severity.** Only blockers and should-fixes gate sign-off. Nits never gate.
4. **Progress check.** Every round must cut the open gating findings.
   - If a round finds as many or more, stop and bring it to the owner with the list. Do not loop.
5. **No silent waits.**
   - Every job runs with a completion notice.
   - A job not done in 20 minutes gets checked, and the owner is told what it is doing.
   - Each round's start and end time goes on the board.
6. **Requester gate before review.** I look at the build's screenshots and numbers before the reviewers do. Obvious problems go back to the builder first.
7. **Copy.**
   - All new public text goes to the owner in one request, before building.
   - The board keeps an approved-copy list.
   - Reviewers check against that list instead of re-raising approved text.
8. **Parallel.**
   - Sol and Opus review at the same time.
   - The builder fixes both reviewers' findings in one round.
   - Independent changes build at the same time.
9. **Gamma.** Gamma is pre-approved once a change has all three sign-offs. Prod still needs the owner's OK.
