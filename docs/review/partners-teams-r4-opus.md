VERDICT: sign off (round 4, commit 16e8852), on everything except the Hype check on gamma, which stays open until it is run after deploy

Opus reviewer, round 4, 2026-12-08. Code `smst-wt-groups` at `16e8852`, read-only. File refs are `js/partners.js` unless named. I wrote this before reading `partners-teams-r4-sol.md`.

How I checked:
- `tools/test_partners.py`: 32 pass. `tools/check_styles.py`: OK. `build_site.py`: OK.
- Local build served on :8143 (stopped after).
- Chromium 1920x1080: MiLwOrkZ's list page and all 7 team pages, both toggles. For each team and toggle I compared the new `partnersElites` against the round-3 rule on the real data. I also read the captions and checked for "Needs the mod", page overflow and page errors.
- WebKit iPhone 16 portrait and landscape: the pair (Splitswigs), the trio with extras (Atkins + Splitswigs) and the 4-player group, both toggles. I measured the toggle buttons, the lineups W–L cells and table overflow. I compared the toggle with the Players page `.roster-seg-btn`.
- Looked at all seven `shots/r4-*.png`.

## Round-3 findings

| # | Finding | Status |
|---|---|---|
| Opus 1 / Sol 1 | Phone toggle clipped | Fixed. The phone overrides are gone (diff at `:489-491`). On iPhone 16, both orientations: each button is 38 px tall, `nowrap`, and the text fits (`scrollWidth <= clientWidth`). The control is 282 px wide, and the 4 views I checked have no page overflow. The buttons are the same height as the Players page's (38 px). |
| Sol 2 | Elites only a player outside the group finished counted 0 | Fixed (`:199-212`). An elite now counts if any copy marks it won, a later elite or boss is listed, or the run was won. The new test covers all three cases. On real data the new count equals the old one on all 14 views (for example Atkins + Splitswigs: 68 exact, 82 together). So the change adds no elites the data can't back, and none of the shown numbers moved. One narrow gap is left: finding 1. |
| Opus 2 | Phone W–L breaks at the dash | Fixed (`:468`, `:638`, `:644`). W–L reads "2–4" on one line on the trio "Played together" view (r4-iphone-portrait-trio.png and my own capture). Rows with an "Also in the run" pill are still taller, which is fine. |
| Opus 3 / Sol 3 | Hype local vs gamma | Open, and it can only be checked on gamma. I agree with the proposal in r4-fixes: deploy to gamma after this round, then record the comparison. |
| Opus 4 | List headings smaller than the tiles; "Partners" twice | Fixed (`:446`, `:556`, `:565`). The list has two h2s, "Groups" and "Partners", both 22 px (`--fs-sec`, white). This matches the Players page `.site-list > h2` (`site/players.css:300`). The page heading is dropped and the tab names the page. |
| Opus 5 | Lineups empty space | No action, as agreed. |
| Opus 6 | Wrong "Includes games with other players." | Fixed (`:681`). The 4-player group (7 = 7) shows no caption. Every team where "Played together" holds more games shows it. |
| Opus 7 | Missing party list counted as disagreement | Fixed (`:157`), with a test. A different `won` still counts as a disagreement (`:155`). |
| Opus 8 | "Needs the mod" twice | Fixed. "Needs the mod" appears on none of the 14 views; the approved caption stays. |

## Findings

1. **Elites: "the run goes on" only looks at later elite and boss fights (nit, no live case).** `js/partners.js:203-209`.
   - Evidence: `lists` keeps only elite and boss fights. Take an elite where every selected player died and only an outsider survived, with the run then lost in a hallway fight before the next elite or boss. That elite is last in the list (`k == longest - 1`), the run isn't won and no copy marks it won, so it counts 0.
   - On real data the new rule and the round-3 rule give the same totals on every view, so no shown number is affected.
   - Fix (optional): decide "goes on" from the full `fights` list, so any later fight of any type counts. Keep the elite/boss list for the position match.

2. **The proof shot r4-iphone-portrait-trio.png shows the Favourites panel with no card art (nit, evidence only).**
   - Evidence: the panel shows only captions ("in 3 of 27 runs, Pick 100%, Win 67%"). The `.cardface` images are `loading="lazy"` and hadn't loaded when the full-panel capture was taken. My own WebKit capture shows the same. After scrolling them into view they load (`naturalWidth` 224, image served 200). The site isn't broken.
   - Fix: none in code. Scroll before taking full-page proof shots so the packet doesn't look like a missing-art bug.

## Notes (not findings)

- The site-wide Feedback tab still covers content on phone: the "in 26 of 27" OP cell in the trio shot, and the Atkins + Splitswigs W–L on the list. On desktop it sits on the Lineups panel edge. It isn't part of this change and is left for the owner or a separate change, as agreed in round 3.
- Hard rules:
  - Fun over competition: no leader marks or ranking, and tiles sort by runs.
  - Only site controls: `.roster-seg` is now unmodified, and the rest is as in round 3.
  - Data stays: Splitswigs' 345 / 140 / 5 and Flawless 0 are still shown, no row went missing, and the elite totals are unchanged on the real data.
  - `check_styles` passes.
- Owner calls A (exact group) and C (copy) are settled per the board. The new list headings "Groups" and "Partners" are existing copy.

## Sign-off

I sign off on round 4 at `16e8852` for everything except the Hype local vs gamma check. That check stays open until it is run on gamma after deploy and the numbers are recorded in the packet. Neither finding above blocks.

## Reconcile with Codex Sol (Opus reviewer, 2026-12-08, after writing the findings above)

`partners-teams-r4-sol.md` exists but was empty (0 bytes) when I read it, so I have nothing to reconcile yet. In round 3 the Sol file was a locked placeholder, so this may be the same problem. Reconcile again once Sol's round-4 file has content.
