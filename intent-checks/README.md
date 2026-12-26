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
  "player": "slug",                      optional; a profile that has the data the check needs
  "rederive": true,                      optional boolean, local runs only; see "Re-derived data" below
  "checks": [
    {
      "name": "...",
      "path": "/u/{player}",             {player} is replaced by "player" (default splitswigs)
      "viewport": [1920, 1080],          optional
      "touch": true,                     optional: a touchscreen context (needed for tap)
      "ready_when": "css selector",      required; visible only once the page has loaded its data
      "upload_stub": {"files": [{"name": "1.run", "text": "{}"}], "result": {...}},   optional: for the /upload page, stands in for sign-in, the upload URL, S3 and the result poll, so a pick_files step can run on any stage
      "steps": [                         optional, run in order
        {"click": "selector"},
        {"tap": "selector"},                  a finger tap; needs "touch": true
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
        {"selector": "...", "new": true, "visible": true}
      ]
    }
  ]
}
```

- At least one expectation in the whole spec carries `"new": true`. A `new` expectation must FAIL on the baseline build
  (`origin/main`) and pass everywhere else; the others must pass on both.
- Unknown keys or operators are errors, so a typo fails at `ready`.
- `ready_when` comes first: if it never becomes visible the check is inconclusive (never a pass, never proof of a
  baseline). A step that fails is a failure (inconclusive on the baseline).
- `topmost` needs the first match visible. It scrolls it into view, clips its box to the viewport and hit-tests a grid
  of points inset 6px from its edges: every one must return the element or a descendant. A part hidden by a scroll box counts as covered.
- Each expectation waits up to 5 seconds for its condition; a failed assertion is never retried.
- Write the user-visible delta: counts per mode, per-character cards for a named character, the legacy element gone,
  exact text. A positive loaded state always comes before a negative assertion.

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
