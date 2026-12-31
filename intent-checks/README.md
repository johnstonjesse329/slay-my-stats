# Intent checks

One JSON file per UI branch: `intent-checks/<slug>.json`, where the slug is the branch name with each run of
characters outside `a-z0-9` replaced by `-` (`feature/Both_View` becomes `feature-both-view`). It says what the branch
is meant to change for a visitor, as assertions a browser can check in seconds. `tools/release.py ready` runs it on the
branch's own build and on the `origin/main` baseline; `ship.py` runs it again on gamma and on prod. See "Releases" in
`docs/development.md` for the flow and `tools/intent_check.py` for the runner.

## Schema

```
{
  "branch": "<exact branch name>",
  "summary": "one line: what changes for the user",
  "acceptance": ["plain-language criterion", "..."],
  "numbers": "none",                     required by `ready` for a UI change; see "Numbers" below
  "player": "slug",                      optional; a profile that has the data the check needs
  "rederive": true,                      optional boolean, local runs only; see "Re-derived data" below
  "reparse": {"uploads": ["<stamp>"]},    optional, needs "rederive": true; see "Re-parsed uploads" below
  "checks": [
    {
      "name": "...",
      "path": "/u/{player}",             {player} is replaced by "player" (default splitswigs)
      "viewport": [1920, 1080],          optional
      "engine": "webkit",                optional: "chromium" (default) or "webkit" (Safari's engine); see "Engine" below
      "touch": true,                     optional: a touchscreen context (needed for tap)
      "ready_when": "css selector",      required; visible only once the page has loaded its data
      "patch_runs": {"mod": "SpeedX", "which": "newest"},   optional; see "Patched runs" below
      "hold_months": true,               optional boolean; see "Held month files" below
      "hall_stub": {"feats": {}},                       optional; see "Stubbed Hall of Fame" below
      "fight_demand_stub": {"encounters": {}, "cuts": {}},   optional; see "Fixed fight figures" below
      "upload_stub": {"files": [{"name": "1.run", "text": "{}"}], "result": {...}},   optional: for the /upload page, stands in for sign-in, the upload URL, S3 and the result poll, so a pick_files step can run on any stage
      "steps": [                         optional, run in order
        {"click": "selector"},
        {"tap": "selector"},                  a finger tap; needs "touch": true
        {"swipe": "selector"},                a one-finger upward swipe (120 px) from the first match's centre; needs "touch": true; fails if missing or off screen
        {"select": ["selector", "value"]},
        {"fill": ["selector", "text"]},
        {"wait_for": "selector"},
        {"pick_files": "selector"},      choose the upload_stub files in a folder input
        {"scroll": ["selector", 300]}    set the first match's scrollTop at once (a positive integer); fails if missing or it did not move
      ],
      "expect": [                        at least one
        {"selector": "...", "count": 3},        one operator each:
        {"selector": "...", "min": 1},          count | min | max (non-negative integers)
        {"selector": "...", "max": 0},          absent: true | visible: true
        {"selector": "...", "absent": true},    text: "substring of an element's text"
        {"selector": "...", "text": "..."},     attr: ["name", "value"]
        {"selector": "...", "topmost": true},   topmost: true: nothing is painted over the first match
        {"selector": "...", "style": ["font-size", "24px"]},   style: ["css-property", "computed value"] of the first match
        {"selector": "...", "new": true, "visible": true},
        {"request": "regex", "min": 1},         in place of a selector: count requests, with min or max
        {"chart_updates": "#canvas-id", "max": 5},   in place of a selector: count one chart's updates, with min or max
      ]
    }
  ]
}
```

- At least one expectation in the whole spec carries `"new": true`. A `new` expectation must FAIL on the baseline build
  (`origin/main`) and pass everywhere else; the others must pass on both.
- Unknown keys or operators are errors, so a typo fails at `ready`.
- **Numbers.** `ready` asks every UI change which figures it adds or changes: `"numbers": "none"` (text, layout and
  colour changes), or a list such as `["Run page: header | Gold gained (total)"]`. Each entry is `<page> | <figure>`
  as in the `figures` list of `tools/number_checks/registry.json`, and that figure needs at least one rule there.
- `ready_when` comes first: if it never becomes visible the check is inconclusive (never a pass, never proof of a
  baseline). A step that fails is a failure (inconclusive on the baseline).
- `topmost` needs the first match visible. It scrolls it into view, clips its box to the viewport and hit-tests a grid
  of points inset 6px from its edges: every one must return the element or a descendant. A part hidden by a scroll box counts as covered.
- `style` compares the first match's computed style exactly, so write the value as the browser reports it (`24px`, not
  `1.5rem`; `rgb(255, 0, 0)`, not `red`). The property is in CSS spelling (`font-size`). No match fails.
- Each expectation waits up to 5 seconds for its condition; a failed assertion is never retried.
- `{"request": "<regex>", "min": 1}` (or `"max": 0`) counts the requests the check's page made to its own site, from
  the start of the load. The regex is searched in each request's path and query (a `/auth/` path keeps no query), with
  `{player}` replaced. Cached answers count too. A failure shows the pattern and the count, never the addresses. It is
  for a change that shows only in what is requested; `ready_when` must name something drawn after those requests.
- `{"chart_updates": "<css selector of a canvas>", "max": N}` (or `"min"`) counts the Chart.js updates of that canvas
  since the page began loading, every chart built on its id together. The runner counts them itself and reads once the
  page is quiet (500 ms with nothing in flight and no new update, inconclusive after 10 s), once per selector in a check.
  No canvas, no live chart on it (a destroyed one counts as none), no hook or no update is a failure, and inconclusive on the baseline. It is for a change that shows only in how often a chart
  redraws.
- Write the user-visible delta: counts per mode, per-character cards for a named character, the legacy element gone,
  exact text. A positive loaded state always comes before a negative assertion.

## Engine

Checks run in Chromium. A check for behaviour only Safari's engine shows carries `"engine": "webkit"`; with
`"touch": true` and a phone `viewport` it stands in for an iPhone. A `tap` step is a finger's; a `click` step is a
mouse's, in a touch check too. `swipe` is Chromium only. An engine that will not start fails the run, never passes it
(`playwright install webkit`).

## Re-derived data

The local build serves the player's STORED profile, so a change whose visible effect comes from how a run is
derived at ingest (the per-fight numbers read from an event log, say) shows nothing locally: the branch and the
`origin/main` baseline both read the same stored numbers. Set `"rederive": true` for such a change. In a local run
(`release.py ready`, `release.py intent run local`) each build then gets its own scratch copy of the player's stored
profile and event logs, re-derived with THAT worktree's own code (`rebuild_profiles.rederive_measured`, in a subprocess
in the worktree: the baseline reproduces the old numbers, the branch the new ones), and is served from the copy. The
copy lives under `D:\smst-intent-scratch\<slug>\<branch|baseline|release>` (`SMS_INTENT_SCRATCH` moves it), is created
fresh and removed afterwards; the main checkout's `local_data` is only read. If the re-derivation fails or reads no
log, the run is refused or inconclusive, never a pass. Gamma and prod runs ignore the key (they read live data, which
the deploy re-derives). Leave it out for any change that does not alter stored numbers: those run exactly as before.

## Re-parsed uploads

`rederive` alone re-reads stored event logs; it does not re-run the parser, so a parser change (what `run.py` or ingest
puts on a run) still shows the old values locally. Such a spec also names the raw uploads that hold the runs it asserts on:

```json
"rederive": true,
"reparse": {"uploads": ["20260101T000000Z"]}
```

Each entry is only the timestamp at the start of an upload's file name. Never write the whole name: its random suffix
is a lookup token on the public site and this repo is public, so a value with the suffix is refused. The stamp must
match exactly one file under the main checkout's `local_data/raw/<the player's Steam id>/`. Before re-deriving, each
build sends that upload through its own ingest (`handler.process_upload`) into its scratch copy: the runs in it are
replaced by that worktree's parse and every other stored run stays. The newest upload holding the run is normally the
one to list. No matching file, or more than one, refuses the run; so does an upload that gives the player no run or
has any run held or rejected (the refusal gives the counts). Gamma and prod runs ignore the key.

## Stalled data downloads

If a page never shows `ready_when` while one of its data files (same-origin `/users/...` `.json` or `.json.gz`) has been
pending over 5 s, failed at network level, or took over 10 s, the runner loads that check once more in a fresh browser
context and prints a `RETRY` line naming the file. A second stall is inconclusive. Nothing else is retried: not a failed
expectation or step, an HTTP 4xx/5xx, or a page that stays unready with its data delivered. A download the page cancelled
itself and the optional `_fight-demand.json.gz` never count as stalled, and after an HTTP 5xx on any data file or an
uncaught page error there is no retry (a 404 alone does not switch it off). With a screenshot folder,
the first try's screenshot is kept as `...--stalled.png`.

## Held month files

A change to what the page shows while it is still loading can't be seen once the data is in. A check may carry
`"hold_months": true`: every month-file request (`/users/<slug>/<YYYY-MM>.json.gz`, with any query) is intercepted in
the browser and left unanswered, on every build and stage, so the page stays in its loading state. The profile summary
and everything else load as usual, and the held files never count as a stalled download. `ready_when` must name
something drawn before the months arrive (`#player-name`). The page gives up on silent downloads after a while, so
assert on what it shows in the first few seconds.

## Patched runs

A change that only shows on a run made with a particular mod (`mods` list of the run) can't be proved when no stored
profile has such a run. A check may carry `"patch_runs": {"mod": "SpeedX", "which": "newest"}`. Before the page loads,
the runner intercepts the player's month files (`/users/<player>/<YYYY-MM>.json.gz`) in the browser and adds
`{"id": "SpeedX", "version": "1.0"}` to the `mods` list of exactly one run: the newest run (highest `ts`) of the newest
month (last key of the summary's `months`). The patch is the same on every build and stage (branch, baseline, gamma,
prod); it edits only the browser's in-flight copy, nothing is written to disk or S3, and `rederive` is unaffected.

- Only `"which": "newest"` exists. `mod` is a mod id (`A-Za-z0-9_.-`). Unknown keys or values are errors.
- If the player has no month file or no run to patch, the check FAILS (inconclusive on the baseline), never passes.
- The patched run is a stand-in: write expectations about what the page does with such a run, not about its real data.

```json
{
  "name": "A SpeedX run shows the mod chip",
  "path": "/u/{player}",
  "ready_when": ".example-run-list .example-row",
  "patch_runs": {"mod": "SpeedX", "which": "newest"},
  "expect": [{"selector": ".example-run-row .example-mod-chip", "min": 1, "new": true}]
}
```

## Fixed fight figures

Run and act ratings read winners' averages and cut points that the site recounts every night, so a check on one would
move under it. A check may carry `"fight_demand_stub": {"encounters": {...}, "cuts": {...}}` (the shape of
`fight_demand.json`, only the encounters the asserted run fought). The runner serves it in the browser in place of both
copies the page can read, the one in `catalog.json` and the live `users/_fight-demand.json.gz`, the same on every build
and stage. A check whose `catalog.json` could not be replaced FAILS (inconclusive). Ratings of other fights read as
unrated, so assert only on the run whose figures the stub holds.

## Stubbed Hall of Fame

A change that only shows on a Hall of Fame row no stored data has (a mod character with no head icon, say) can carry
the whole `users/_hall.json.gz` document: `"hall_stub": {"v": 1, "feats": {...}}` (shape:
`infra/lambda/ingest/hall.py`; `feats` is required, unknown top-level keys are errors). The runner answers the page's
request for that file with it in the browser, the same on every build and stage; nothing is written to disk or S3. A
check whose page never requests the file FAILS (inconclusive), never passes. Write expectations about what the page
does with such rows, not about real records.

### Made-up chest log

No stored run has `relicRolls` (the mod's multiplayer chest log), so a check of the Partners page can add one:
`"patch_runs": {"relic_rolls": [<chests>], "which": "linked", "with": "<partner slug>"}` sets that list on the
player's newest run that `_coop.json.gz` links with that partner and nobody else, in whichever month file holds it.
It is in the browser's copy only, like the mod patch, and the check fails when there is no such run.

## Example (fictional selectors, for illustration only)

```json
{
  "branch": "feature/both-view-cards",
  "summary": "The Both view lists one card block per character",
  "acceptance": [
    "In the Both view each character has its own card block",
    "The old combined block is gone"
  ],
  "player": "splitswigs",
  "checks": [
    {
      "name": "Both view splits cards by character",
      "path": "/u/{player}",
      "ready_when": ".example-run-list .example-row",
      "steps": [{"click": ".example-mode-toggle [data-mode='both']"}],
      "expect": [
        {"selector": ".example-char-cards", "min": 2, "new": true},
        {"selector": ".example-char-cards[data-char='ironclad'] .example-card", "min": 1, "new": true},
        {"selector": ".example-combined-cards", "absent": true}
      ]
    }
  ]
}
```
