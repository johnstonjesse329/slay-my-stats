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
  "checks": [
    {
      "name": "...",
      "path": "/u/{player}",             {player} is replaced by "player" (default splitswigs)
      "viewport": [1920, 1080],          optional
      "ready_when": "css selector",      required; visible only once the page has loaded its data
      "steps": [                         optional, run in order
        {"click": "selector"},
        {"select": ["selector", "value"]},
        {"fill": ["selector", "text"]},
        {"wait_for": "selector"}
      ],
      "expect": [                        at least one
        {"selector": "...", "count": 3},        one operator each:
        {"selector": "...", "min": 1},          count | min | max (non-negative integers)
        {"selector": "...", "max": 0},          absent: true | visible: true
        {"selector": "...", "absent": true},    text: "substring of an element's text"
        {"selector": "...", "text": "..."},     attr: ["name", "value"]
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
- Each expectation waits up to 5 seconds for its condition; a failed assertion is never retried.
- Write the user-visible delta: counts per mode, per-character cards for a named character, the legacy element gone,
  exact text. A positive loaded state always comes before a negative assertion.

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
