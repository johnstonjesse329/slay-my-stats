# Clean up merged branches and worktrees

After a change is pushed and merged, fetch and verify it is present on the
intended upstream branch (`origin/gamma` for Gamma work, `origin/main` for
production work). Remove the completed worktree and its local topic branch
before closing the task. Keep active branches and any unique or uncommitted
work. Remove worktrees ONLY with `python tools/worktree_remove.py <worktree>`,
never with `git worktree remove` or `rm -r` directly: it finds every junction
and symlink at any depth, unlinks them without touching their targets, and
checks the main checkout's art folders before and after (exit 3 on any loss).
Use `--dry-run` first. Run it from outside the worktree being removed (it
refuses otherwise). A hand-listed link check once missed junctions and a
plain removal emptied the main checkout's art folders.

# The C: drive is not scratch space

Experimental work here once left a virtualenv on `C:` holding over two million
files, which slowed the machine and every indexer on it. The repo lives on `E:`,
but Python and browser tooling still default to `C:`: the pip and uv caches,
Playwright's browsers, `%TEMP%`, and any venv created outside the repo.

- Install only into the repo's `infra\.venv`. Do not add packages to the system
  Python, and do not create a second venv outside the repo for one experiment.
- After an experiment, remove what it left behind: throwaway venvs, generated
  `local_data/` output, `.playwright-mcp/`, a stale `dist/`, downloaded archives
  and temp copies. Keep `infra\.venv` — it is gitignored and reused.
- When the work is done, purge what the installs cached: `python -m pip cache purge`,
  `uv cache clean`, and delete downloaded browser builds that are no longer needed.
- Before calling a long task finished, check the counts below and clean up if they grew:

```powershell
foreach ($p in "$env:LOCALAPPDATA\pip\cache", "$env:LOCALAPPDATA\uv\cache",
               "$env:LOCALAPPDATA\ms-playwright", "$env:TEMP") {
    "{0,10:N0} files  {1}" -f (Get-ChildItem $p -Recurse -File -Force -ErrorAction SilentlyContinue |
        Measure-Object).Count, $p
}
```

# Visual review baseline

Treat a `?` in a card or relic art slot as a missing-art defect. Record the page,
item ID, and upgrade or variant, then check the catalog lookup and the deployed
asset response. Check the portrait and baked face separately, since a full card
can render while its preview has no art. Verify the preview image loads after the
fix. The synergy explorer logs `Missing synergy preview art:` with the item ID
once per page when its art lookups are exhausted.

For Gamma UI changes, let the user drive visual review. After the deployment
smoke check, give them a direct Gamma link and the specific controls or charts
to inspect. Run basic correctness checks, then deploy. Run additional browser
reviews only when requested or needed to diagnose a reported failure.

For UI changes and "what does this look like" reviews, use these reference
devices unless the user explicitly requests another size:

- Desktop: 1920 × 1080 viewport.
- iPhone 16: portrait and landscape, using Playwright's named iPhone 16 device
  presets (including touch, scale factor, and browser viewport/chrome settings).

Inspect all three layouts. Prefer WebKit for the iPhone checks when available.
Do not substitute generic desktop or phone dimensions for these baselines.

# Styling

Text at the same level reads the same size on every page. Font sizes come
from the type scale in `dashboard.css` `:root`:

| Token | Size | For |
|---|---|---|
| `--fs-xs` | 14px | tags, counts, uppercase labels, phone table headers. The floor: no text is smaller, phone blocks included. |
| `--fs-sm` | 15px | secondary text, descriptions, nav links, buttons and pills |
| `--fs-md` | 16px | names, primary text, small headings (h2, h3), a number inside a tile or a header row |
| `--fs-lg` | 24px | headline numbers (the Overview cards), page titles |
| `--fs-xl` | 32px | the biggest numbers (run records), the title on a page's slim band |
| `--fs-fig` | 18px | a supporting figure, button text, a name on a tile |
| `--fs-lead` | 20px | the hero sentence, a player card's name |
| `--fs-sec` | 22px | section headings, tile names (OP runs), a character's name in the tracker |
| `--fs-num` | 30px | the lead figure of a tile (the four totals, Home stats, "All wins") |
| `--fs-big` | 36px | the big four on a run's banner, the tracker's lead summary figure |
| `--fs-asc` | 44px | a tracker ascension, a player's name on their band |
| `--fs-out` | 52px | the outcome word on a run's banner |
| `--fs-hero` | 56px | the home page's headline |

- Outside a phone/narrow block, every `font-size` is `var(--fs-*)`. A phone/narrow
  block is an `@media` that caps the width at 900px or less (or the height at
  600px, landscape phones) or any `@container (max-width: ...)`. Inside one a raw
  size is fine if it is at least 14px.
- `python tools/check_styles.py` enforces both rules over `dashboard.css`,
  `site/*.css` and inline `font-size` in `js/`, `site/*.js` and `run.py`. The
  pre-commit hook runs it when any of those are in a commit. A real exception (a
  glyph, a count inside a badge, the hero headline) goes in its `ALLOW` list with
  the reason; "looked better smaller" is not one.
- Pop-up boxes (the floor box, tooltips, pop-overs, dropdowns) get their size limits
  (`max-height`, `height`, `max-width`, `overflow*`) in one place: between
  `/* popup-sizing:start */` and `/* popup-sizing:end */` in the stylesheet. A second
  rule on the same box once beat the shared placement and cut it off with scrollbars
  while the window had room. `python tools/check_styles.py` fails on such a rule
  anywhere else; a new pop-up root class goes in its `POPUP_ROOTS`. The result is
  checked in a browser by `python tools/check_popups.py` (starts its own local
  preview from `dist/`, so build first): every pop-up on a solo and a multiplayer
  run, at 1600x790, 1920x1080 and 1280x720, must be on screen, scroll only when
  the window is too small, stay off what it describes and not be clipped. Run it
  after touching a pop-up, its placement code or its CSS; `-v` lists passes,
  `--shots DIR` saves a picture of each failure.
  A gamma deploy runs it at 1600x790 and 1920x1080 before uploading (about a minute) when a file
  that changes a page it visits (`FILE_PAGES` in `tools/ui_checks.py`) changes, and stops on a failure; `DEPLOY_SKIP_POPUPS=1` skips
  that. A new script that places a pop-up goes in the `popups` row (or `SHARED` if every page loads it).
- Card faces (`img.cardface`) come in four sizes, the `--card-s|m|l|xl` tokens in `dashboard.css` `:root`
  (64 / 104 / 144 / 216px, phone 48 / 64 / 80 / 216): s synergy chips, m Cards table thumbs and What-if
  lanes, l Cards favorites, OP boards and the map node box, xl run deck tiles, the Seeds deck and the floor
  box (a cap, a phone's deck fills its columns). JS calls `renderCardFace(id, up, "s"|"m"|"l"|"xl")`; CSS
  never sets another width on a face. The hover card pop-up and the phone lightbox are reading views and
  size themselves (`READING_VIEWS` in `tools/check_styles.py`, which fails on anything else).
- Nothing may scroll the page sideways or be cut off. `python tools/check_overflow.py` (starts its
  own local preview from `dist/`, so build first) opens a profile's Overview, Runs, a solo and a
  multiplayer run, Seeds and Relics, plus Players and OP runs, at 1280x720, 1600x790 at 1.25 scale,
  1920x1080 and a 390x844 phone, with a 64-character player name and runs with an empty or missing
  character injected. It fails on a page wider than the window and on a clipped or spilling run
  banner stat, seed, name, relic tile name or site bar link; `--shots DIR` saves a picture of each
  failure. A gamma deploy runs only the browser checks its changed files can reach, and on only the pages
  they can change: `tools/ui_checks.py` holds the table (each check, the pages it visits, its weight) and
  `FILE_PAGES` (the pages each script can change, traced from the page renderers). A long check
  (`check_overflow`, `check_numbers`, `check_cls --still`) is cut into jobs by window size and page
  (`--pages`, `--sizes`, `--still-sizes`); checks that carry state across tabs stay whole. Jobs run side by
  side with a timeout on each. A stylesheet, the build or a script every page loads (`SHARED`) runs every
  check on every page; a file no list names runs everything and prints
  `unmapped: <file> (add it to tools/ui_checks.py)`; any changed `js/` or `site/` script also runs
  `check_bundle_smoke` (every page, no script error, ~10 s; it waits for each tab's `data-ready` mark from `js/page-nav.js`, no sleeps). A new stylesheet, page, script or check goes in
  that table (a test fails until it does), a new page-renderer call across files goes in `FILE_PAGES`.
  `DEPLOY_SKIP_OVERFLOW=1`, `DEPLOY_SKIP_POPUPS=1` and `DEPLOY_SKIP_PARTNERS=1` skip their groups. By hand,
  after `python build_site.py`: `python tools/ui_checks.py --changed origin/gamma` runs the same selection
  on what your checkout changed (commits and uncommitted work; `--dry-run` only lists the jobs),
  `python tools/ui_checks.py --all` runs everything for a nightly sweep (`--full-cls` adds the 6-minute
  `check_cls`). Use `infra\.venv`'s python.  The overflow check also covers 1100x800. A long name wraps (`overflow-wrap: anywhere`, `min-width:
  0`) and the number or tag beside it keeps its size (`flex-shrink: 0`); ellipsis only where a tap shows
  the full text.
- `python tools/check_run_data.py` lists local runs whose character is empty or missing (the site
  leaves them out of the character list). It is a report, not a build blocker.
- A new floating box (anything positioned next to a trigger) is placed with `placePopup(box,
  anchor, opts)` from `js/popup-place.js`, never with its own clamp maths: it picks a side, keeps
  the box inside the window and below the sticky bars, off the anchor and `avoid` rects, and
  stamps `box.dataset.placed`. Hover, focus, dismissal and content stay with the caller; use
  `watchPopup` when the box can grow after it opens (late images). Give the box a line in
  `INVENTORY` in `tools/check_popups.py` (`helper`, or `exception: <reason>`): the check fails
  for a helper box shown without the stamp and for a floating box it finds that is not listed.
- One of a few choices side by side (a mode switch, a sort): reuse the segmented
  control, `.roster-seg` with `.roster-seg-btn` buttons (`site/players.css`).
- Tabs, pagers, "show more" and small toggles are pills: `class="pill"` (add
  `pill-sm` in a line of text or a heading row), base in `dashboard.css`. Selected
  is `aria-selected="true"` or `aria-pressed="true"`; off is `disabled`. A pattern
  that needs its own colour or layout keeps a rule for just that on top.
- One control system: 40px tall, 6px radius, idle transparent with dim text, hover
  `rgba(255,255,255,.06)`, selected `--raise` with white text. Gold is never
  selection; it is for achievements (A10, Victory), the brand and the page's one
  primary action (`.upload-btn`). Focus is a 2px gold ring, 2px off the control.
- The filter chips (`.toggle-btn`, `.char-btn`) and the gold upload button
  (`.upload-btn`) are the other two looks. Don't add a fourth button style.

# Run database (DuckDB)

Questions about run data (what winners pick, deck makeup, fight damage, pick rates)
are answered from the local DuckDB, not by loading run JSON in a script. It holds
every published run from every player as SQL tables and answers in under a second.

- File: `local_data/run_db/runs.duckdb` in the repo folder (ignored by git).
- Builder: `tools/run_db.py`. Its docstring is the reference for tables, the floor
  convention and example queries. `tools/test_run_db.py` covers it.
- DuckDB is installed in `infra\.venv` (`infra/requirements-dev.txt` lists it).
  Do not install it anywhere else.

## Query it

Open it read-only, so several sessions can read at once and nothing can change it:

```powershell
infra\.venv\Scripts\python.exe -c "import duckdb; c = duckdb.connect(r'E:\GitHub repos\slay-my-stats\local_data\run_db\runs.duckdb', read_only=True); print(c.execute('select count(*), max(started) from runs').fetchone()); print(c.execute('select * from meta').fetchall())"
```

- Filter on `runs.solo_standard` for single-player standard runs. Runs with only our
  own mod loaded still count.
- `fights` lists elite and boss fights only. `timeline` has every floor.
- The card table's key column is `cards.card`.
- Run quick queries in the main session. Do not hand them to a subagent.
- Do not read `local_data/raw` or `gamma_raw` JSON for analysis. Those folders hold
  a small part of the runs.
- Never print Steam IDs. `local_data/ids/` file names are Steam IDs.

## Game versions: a card is not the same card in every run

The game is in early access and cards get reworked. A figure that mixes runs from
before and after a rework describes a card that no longer exists. Expect a Fight
has been three different cards: an energy card, then Block that grows with
Strength, and from v0.113.0 Block plus cheaper Attacks. Before any figure about a
card, relic or fight:

1. Read its history: `SELECT build, released, channel, verb, text FROM changes WHERE card = '<id>' ORDER BY build_key`.
   For relics, events and enemies, search `changes.name` or `changes.text`.
2. Count only runs on or after its last real change: join `card_last_change` and
   keep `runs.build_key >= card_last_change.build_key`. A `Changed` line can be a
   wording fix, so read the text before trusting the cut-off.
3. Report the version range, the date range and the run count beside the figure.
   When the current version has few runs, say so. Do not pad the sample with runs
   from an older version of the card.

- `runs.started` is the date played and `runs.build` the game version.
  `runs.build_key` is the same version as a number that sorts (v0.113.1 is 113001).
- Compare versions, not dates. The main branch runs behind the beta branch, so a
  v0.111.1 run played after v0.113.0 came out still has the v0.111 cards.
- `builds` has one row per version with its release date and branch.
- `runs.beta` marks runs on a beta build (`tools/game_builds_policy.json`, owner-maintained). They are
  not `solo_standard` unless the database was built with `--include-beta` (changing it rebuilds the whole database), so a
  study never mixes them in by accident. `runs.installed_game_version` is what the mod said was installed
  at upload; the run's own `build` decides which game's data applies.
- The `cards` table and the mod's card data describe the current game only.
- Patch notes list what the studio wrote down. A rework can also arrive in a
  Major Update summary without its own line, so when a pick rate or win rate
  jumps between versions, treat it as a possible unlisted change and check.
- With no cut-off to apply (a whole-deck or whole-run question), prefer recent
  versions and state the range used.

## Check it is fresh before relying on it

The database is a snapshot. Before quoting numbers, read `built_utc` and
`patch_notes` in `meta` and the newest `started` in `runs` (the command above
prints them). Rebuild when any of them is older than the question needs, and
always before a study that feeds a rule or a public number.

## Refresh and rebuild

Sources are the repo folder's `local_data/users/` and `local_data/ids/`, copied
from production, `card_data.json`, and the game's public Steam patch notes. The
sync only reads on the AWS side.

```powershell
$env:AWS_PROFILE = 'sms-claude'
aws s3 sync s3://slay-my-stats-data/users/ "E:\GitHub repos\slay-my-stats\local_data\users" --exclude "_uploads/*" --only-show-errors
aws s3 sync s3://slay-my-stats-data/ids/ "E:\GitHub repos\slay-my-stats\local_data\ids" --only-show-errors
infra\.venv\Scripts\python.exe tools\run_db.py --fetch-notes
```

- Run the builder from a worktree that has `tools/run_db.py`, with the repo
  folder's Python. It reads and writes the repo folder's `local_data/` by absolute
  path, so which worktree does not matter.
- `--fetch-notes` downloads the patch notes to
  `local_data/patch_notes/steam_news.json` first. Without it the build uses the
  copy on disk. Fetch after every game patch.
- A rebuild drops and recreates the file (under 20 seconds for 14,500 runs). It
  fails while another session holds the file open. Close your own connection and
  try again. Do not delete the file by hand.
- `users/_uploads/` is closed to the agent role on purpose. Leave the exclude in.
- `local_data/users/` also feeds local previews, so a refresh changes what a
  preview shows. That is wanted.
- Rebuild after `card_data.json` changes (a game patch): card costs and types
  come from it.

## Turn logs

The `tel_*` tables are copied from a second DuckDB of per-turn logs.
`runs.tel_run_key` links a run to its log. Its builder,
`tools/power_curve/telemetry_db.py`, is not on `gamma` yet: it lives on the
`deck-diagnostics-backtest` branch, and `tools/run_db.py` points at that
worktree's `local_data/deck_diagnostics/telemetry.duckdb` by default. Until it
lands on `gamma`:

- Pass `--telemetry none` to build without turn logs, or `--telemetry <path>` for
  a copy elsewhere.
- The turn-log tables can be older than the runs. Check the newest run in
  `tel_runs` before using them.
- One run's log can be read straight from production at
  `telemetry/<steam id>/<run start time>.json.gz` in `slay-my-stats-data`.

## When the run record changes

When a change adds, renames or removes a field in the published run record
(`run.py`, the ingest Lambda), update `tools/run_db.py` in the same change: the
table, the docstring and `tools/test_run_db.py`. Then rebuild. The docstring's
"Not loaded" list names what is left out on purpose.

## Deploying

- Deploy only through `python tools/ship.py gamma` or `python tools/ship.py prod --confirm-prod <sha7>`.
  It plans (fetch, pinned full SHAs, merges riding along), sets the flags, pushes `<sha>:refs/heads/<branch>`
  with a lease, then, once `git ls-remote` shows the branch at that sha, deploys exactly that commit (`deploy.py
  --shipped`: under the deploy lock, and a branch that moved on prints `stale: ...` and writes nothing).
  The pre-push hook only validates and refuses a plain `git push` to gamma/main (`use: python tools/ship.py
  gamma|prod`), so nothing goes live before git has taken the ref. It logs to `local_data/deploy-logs/`,
  prints a heartbeat, and exits with the push's code, or the deploy's once the push landed.
- prod needs the owner's approval of the exact sha7 the plan prints. Run `tools/ship.py prod` first to see it.
- Never answer a deploy prompt by guessing a `DEPLOY_YES` value. Under `DEPLOY_NONINTERACTIVE=1` a prompt exits 2
  and names the command to run.
- A STALLED line or a `local_data/deploy-logs/ALERT` file is an alert, not a failure: the deploy holds the lock
  and ship.py is still attached. Check the log, then decide; don't `--break-lock` under an hour.
- `DEPLOY_SKIP_GAMMA=1` and `SKIP_DEPLOY=1` are for humans. So are the `--feedback-table` and `--edge-alarms` deploys the prompt hints name.
- `tools/ship.py <stage> --redeploy <sha>` deploys a commit already on the branch again, without pushing (e.g. after a deploy failed past the push).
- Sessions started in the parent folder need `python tools/ship.py --install-guard` run once (owner step; installs the guard under `~/.claude/hooks/` and merges `tools/claude_settings_parent.json` into that folder's `.claude/settings.json`); `CLAUDECODE=1` already makes deploy prompts exit 2 everywhere.
- `.claude/settings.json` (force-added, since `.gitignore` lists it) registers `tools/claude_push_guard.py`, which
  blocks raw pushes to gamma/main and direct `tools/deploy.py` runs. Tests: `infra/tests/test_ship.py`.
