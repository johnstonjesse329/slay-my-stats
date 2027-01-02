# Development

Part of the [README](../README.md) docs.

```sh
python -m venv infra/.venv
infra\.venv\Scripts\pip install -r infra/requirements.txt      # CDK and boto3 (infra, deploy, live stats recount)

infra\.venv\Scripts\python.exe build_site.py                   # builds dist/
infra\.venv\Scripts\python.exe tools/build_user_blob.py        # your runs -> local_data/ (optional)
infra\.venv\Scripts\python.exe tools/serve_site.py --port 8123 # http://127.0.0.1:8123/
```

`tools/preview.py` is the safe way to preview, in a worktree especially: it builds, restarts the server it owns
(never one it did not start) and prints the URL only after the served `app.<hash>.js` and `dashboard.<hash>.css`
match the files just built. It reads the main checkout's ignored art and profiles by path, never through links
(`python tools/preview.py --port 8090 --path /u/<slug>`; `--stop` stops it).

`tools/serve_site.py` emulates the CloudFront routing. It also stands in for the upload path, running the real
Lambda code against `local_data/` (the same layout as the bucket): `/auth/*` is the ingest Lambda's sign-in (signed
with a key made up each time the server starts, so a restart signs you out) and `POST /auth/upload` its upload URL; the
upload URL it hands out is the server's own `/api/raw-upload`, which stores the file under `local_data/raw/` and
processes it on the spot, in place of S3 and its event. So the upload flow, including a real Steam sign-in, works
locally. Locally the Steam name comes from the public profile XML, unless
you set `STEAM_API_KEY`. `POST /api/ingest/mod` is the mod's door (the mod Function URL's `/mod`); its ticket check is real, so it needs `STEAM_API_KEY`.

```mermaid
flowchart LR
    subgraph local["tools/serve_site.py (127.0.0.1)"]
        dist["dist/<br/>(build_site.py)"]
        users[("local_data/<br/>users/, ids/, raw/")]
        ingest["/auth/*<br/>session.handle()"]
        rawup["/api/raw-upload<br/>handler.process_upload()"]
    end
    b["Browser"] --> dist
    b -- "/users/* only" --> users
    b -- "sign-in" --> ingest
    b -- "POST runs" --> rawup
    ingest --> users
    rawup --> users
    ingest -- "check_authentication" --> steam["Steam OpenID"]
```

Ingest tests:

```sh
infra\.venv\Scripts\python.exe -m unittest discover infra/tests
```

These tests stub Steam and S3. They include a round trip of your real local history, if you have one, which
must match `run.py`'s output exactly, and `tools/validate_parser.py` over that same history, which checks the
parse against the game's own labels.

### Running the suite

While building, run only the test files you touched, and run `tools/run_tests.py --changed` once after review fixes
are in. The full suite is never the default: it
takes `--all --reason "..."`, for a change that really does affect
everything, and the reason is printed in the log.

A `--changed` run that picks more than a third of the test files stops before starting and prints why. Give
`--reason "<why>"`, or set `SMST_TESTS_REASON`.

`infra\.venv\Scripts\python.exe tools/run_tests.py` runs every test file in its own pytest process, several
at a time, and prints one row per file (collected, passed, failed, skipped, errors, seconds, status) plus totals.
Counts come from each process's JUnit XML. It covers `infra/tests`, `tools` and `tools/power_curve`.

Runs in different worktrees take turns, so they do not slow each other past the deadline, and time spent waiting does
not count toward it. A release run (`--base` or `--release`) goes ahead of other waiting runs, and a run already
holding the main turn pauses for it: files already running finish, the release goes, then the run carries on with its
finished results. Paused time is not in the deadline or `wall`. The first wait is not capped unless `--max-wait` is
given; pauses get what is left of 45 minutes (or `--max-wait`) after it, and with under 1,600 s left there is none. A paused run prints `STOPPED:` and is not
green if the worktree changed meanwhile or the time runs out. A run of timed files
adding up to 60 seconds or less does not wait: it runs beside the current one with at most 2 workers.
If whatever starts the run has a time limit, run it in the background, or pass `--max-wait SECONDS` to have it give
up with exit code 2.

**Progress records.** A test run records what it is doing in `progress/` under the shared git folder
(`SMS_PROGRESS_DIR` overrides it), through `tools/progress.py`. Each job has a snapshot (`<kind>-<pid>-<start>.json`)
and a journal (`.jsonl`), and `history.jsonl` gets one row per finished job. Deploys keep their own record (`::step`
lines and `deploy-timings.jsonl`).

A plain run leaves two groups out unless what differs from `--base COMMIT` (default `origin/main`, uncommitted files
included) selects them:

- tests of the workflow tools (`TOOL_TESTS` in `tools/select_tests.py`: the push guard, the data
  refresh branch, the runner and its lock, the git hooks, worktree removal, `whats_at`);
- finished-study tests in `tools/power_curve/` (all but `STUDY_KEPT`: `derive_telemetry`, `fight_demand`,
  `real_runs`, `data_coverage`).

They are selected as under `--changed`, so a diff that cannot be read, or a file that cannot be classified, runs
everything, and so does a base that does not resolve (the run says so). The summary says how many files were left out
and names the base, with the file names on the next line. `--all` runs them too; `--files`, `--calibrate` and `--update-*` always work on the full set.

After a release has moved `main`, the diff against `origin/main` is empty, so pass the commit live was on before:
`tools/run_tests.py --base <sha>`. A run whose HEAD is the base with nothing uncommitted warns that nothing can be
selected. `--base` cannot be combined with `--changed`, which takes its own BASE.

`tools/run_tests.py` (or `--changed [BASE]`, default `origin/main`; uncommitted, new and deleted files included) runs
only the test files the change can break. `--list` prints each one and why. `tools/areas.py` holds the rules:

- A changed test runs. So does every test that imports or names a changed file.
- A Python file that no test imports or names runs the tests of the files that import it (one step, not further).
- Page code (`js/`, `site/*.js`, `site/*.html`) also selects the tests that build or read pages
  (`tools/select_tests.py`).
- A style sheet runs no unit test of its own: its guards and the page checks cover it.
- Docs and images run only the tests that name them.
- A test that scans the tree runs when a file it scans changed (`GUARDS` in `tools/areas.py`).
- A file no check domain owns, a `conftest.py` or a requirements file stops the run with its name. Nothing falls back
  to the full suite.
- A file no test sees is printed as `NO TEST SEES: <file>`.

One failed or timed-out test file is run again by itself. If it passes, the run is green and says
`PASSED ON RERUN: <file>`; the failure stays in the output.

It cannot see ignored local files (game data), or a module loaded through a name assembled at run time or written
only inside a command line string.

**Daily run.** There is no scheduled full run. `tools/daily_tests.py` can still be run by hand or scheduled with
`tools/install_daily_tests.ps1` (`-DryRun`, `-Remove`). The daily data check moves its own worktree
(`E:\GitHub repos\smst-daily-tests`) to the commit live on prod (the site's `build.json`) before it runs, and starts
itself again once if that changed HEAD. If it cannot move, it checks with the code it has, says so in the log and
shows a popup even on a pass. A check of listed runs (`--runs`, `--runs-file`) moves nothing.

- **Time limits.** A full run can outlast a ten-minute foreground command, so run it in the background. Each file
  has a cap of 3x its recorded time, at least 240 s and at most 600 s (240 s with no usable time; `--cap N` applies
  to every file), and the whole run has a deadline (`--deadline`, 900 s). Neither is raised without the maintainer's
  approval. A file well over its recorded time for the run's load (over 2x and 20 s, after scaling by how slow the whole run was, measured on files calibrated alone) prints `!! SLOW`, as a warning only. With fewer than three such files in a run, nothing is called slow. When a limit hits, the process
  tree is killed and the file shows TIMEOUT, or NOT RUN if it never started. Every file or shard that did
  not run is listed by name and the exit code is non-zero, so a run that hit the deadline is never green.
  A preflight line prints the estimated wall time (the longer of the longest shard and total/workers) and
  warns above 60% of the deadline. A file that collects nothing or crashes is reported too.
- **Checking each process.** Every pytest process must leave a fresh, parseable JUnit XML with the expected
  number of tests, and its exit code must agree with the XML; anything else is a CRASH. A test that fails
  and also errors in teardown counts once (the teardown error is judged separately, as `<id> [teardown]`). A sharded file's shards must together cover exactly the ids that
  `--collect-only` lists, or the file is a CRASH.
- **Temp folders and load.** Each child gets its own `TMP`/`TEMP`/`TMPDIR` inside `local_data/run_tests_<pid>_<start>/`
  (on the repo's drive), and one thread each for OpenMP, MKL, OpenBLAS and NumExpr (bytecode goes there too). Each also gets `RUN_DB_PROCESSES=2`, the size of `tools/run_db.py`'s parse pool, unless you set it yourself (unset or empty, `run_db.py` uses one process per CPU). `--workers N` sets how many test processes run at once (default: one per CPU, at most 12). `run_tests.py`, `ui_checks.py` and the export check keep their processes off logical CPU 0 (`tools/cpu_affinity.py`). The folder is removed after
  the run (residue is reported and fails the run); a start-up sweep removes only folders whose runner is dead.
  After the run, any new top-level entry in `tools/` or `infra/` fails it (a new `__pycache__` written by a test that runs `python -I` is removed and mentioned). Tests that pass `dir=` to `tempfile` write
  where they say and must clean up after themselves.
- **Shared within a run.** Processes reuse each other's compiled Python files, even if your shell sets `PYTHONDONTWRITEBYTECODE`.
  The CDK test templates (`synth_templates` in `infra/tests/test_secrets_not_in_lambda_env.py`) are synthesized once per run; a test file run by hand synthesizes every time.
- **No data.** `tools/local_game_data.py` says whether the ignored game data is there. Without it the
  files it lists show NO DATA: counted, not run, not failures, with the missing inputs named. With only part of it
  the run stops with an error. With all of it, those tests run and none may skip for lack of data.
- **No run logs.** The tests that read the synced event logs (`tools/power_curve/telemetry_raw` and `gamma_raw`) skip in a
  checkout without them. A `NO RUN LOGS` line counts those skips per file and the result stays green. The
  daily run copies the logs from the repo folder and does not pass without them.
- **Baseline.** `tools/test_baseline_failures.json` lists the tests known to fail in a checkout without local
  data, each with its normalized failure reason. A test fails the run unless both its id and its reason match
  an entry; a different reason is a new failure. Fixed tests are reported so their entries can be removed.
  - Reasons never hold checkout-specific text: the repo folder, the run's temp folder and the system temp
    folder become `<repo>`, `<run-tmp>` and `<tmp>`, and other drive paths become `<path>`. A baseline with a
    drive letter, a `\Users\` fragment or an absolute path is refused on load and on write.
  - An entry may accept several reasons under `"reasons"`; `--update-baseline` adds a new reason for a known
    test instead of replacing the old ones.
  - The `"_state"` key (`no-data` or `full-data`) records the data state the file was generated in. A run in
    the other state warns that the other state's entries are "not checked".
  - `--update-baseline` needs the same data state as the committed file. To rewrite it for the other state on
    purpose, add `--replace-state`.
  - To regenerate, do a complete unfiltered run (no `--files`, no timeout, no collection error; those are
    never baselined) with `--update-baseline`. It prints the state and what
    it added, removed or changed.
- **Sharding and timings.** `tools/test_timings.json` holds each file's seconds from a quiet, complete run;
  regenerate it with `--update-timings` (complete run only, on an idle machine). That does not refresh a sharded
  file: use `--calibrate FILE...`, which runs each listed file alone and records its seconds. A file recorded over
  `--shard-over` (30 s) is collected, grouped by class (module-level functions are one group) and packed by
  test count into shards of about `--shard-target` (45 s); a class over the target is split by test count (each
  shard runs the class's own `setUpClass`). Results merge under the file ("(N shards)"). A file with no entry
  runs whole and prints a warning; a file marked `!! SLOW` run after run has a stale entry. The longest units start first.
- **Expected empty.** `EXPECTED_EMPTY` in the runner lists browser scripts named `test_*.py` that define no
  pytest tests; they show "EMPTY (expected)" and do not fail the run. Add a file only after checking it has
  no `def test_`, `class Test` or unittest.
- **Browser checks.** The browser checks live in `tools/browser_checks` and are run by hand; the suite does
  not run them.
- **Stalled month downloads.** `python tools/check_month_stall.py` (after `python build_site.py`; needs node) serves
  a local profile over HTTP/2, stalls, resets or slows its month downloads, and fails if the page does not recover
  or show its error as it should. It also reloads in one browser to check that kept month files are not downloaded
  again (a HEAD each, then a download only for a file that changed); `--only warm` times a first load and a reload. It
  is run by hand and never touches a live site.
- **Portraits stay put.** `python tools/check_portraits.py` (after `python build_site.py`; needs Playwright's WebKit)
  opens and closes every character row on the Overview as an iPhone and fails if a portrait or its caret moves.
  `tools/ui_checks.py` runs it with the other browser checks.
- **Run link repeat visits.** `python tools/check_run_link.py` (same needs, plus Playwright's WebKit) opens a run from
  its link at phone size in Chromium and WebKit, and fails if a repeat visit downloads a month file that has not
  changed. If WebKit drops its cache on all three tries, it says so and judges WebKit on the page's requests
  (one HEAD per month, `?v=<ETag>` download addresses, new contents shown). `tools/ui_checks.py` runs it with the
  other browser checks.
- **Page speed reports.** `python tools/check_speed_reports.py` (after `python build_site.py`; about 40 s, `-v` lists
  every report) drives a local preview and checks what `site/speed.js` asks `/perf.txt` for: load and switch times,
  slow taps, pop-ups that shut themselves, script errors, and that no report names a player or run. It needs a local
  profile with a solo run of an older game build and one made with mods, and at least two `game_builds/` snapshots.
  It is run by hand and never touches a live site. An automated browser otherwise sends nothing.
- **Other flags.** `--files` runs a subset, `--workers` sets parallelism, `--no-baseline` treats every failure
  as new, `--collect-check` compares the total with `pytest --collect-only`. `--clean-new` deletes new untracked
  tempfile folders in `tools/` or `infra/`; without it new entries are only reported.
- **Exit and environment.** A failed or timed-out collect check, or a count mismatch, exits non-zero.
  Ctrl-C stops queued files and kills running ones. The child runs drop `PYTEST_ADDOPTS`, `GIT_DIR`,
  `GIT_WORK_TREE` and `GIT_INDEX_FILE`.

### Comparing two copies of the data

`python tools/compare_data.py OLD NEW` lists what differs between two copies of the data store, for a before/after
check of a change. Each side is a folder with `listing.json` or `manifest.json` in it (with `manifest.json`, the store
may be in `data/` below it). It compares every field of every JSON file (not `raw/` or the two lists) and prints a
count and examples per file kind and field path, such as `month:runs[].records.hit.n`. `--expect REGEX` (repeatable,
matching all of such a name) counts meant differences apart, `--out FILE` writes every row, and `--workers N` sets
the processes (4). It writes nothing to either side. A whole file added or removed is only expected by a regex that
spells out `(file)`. A listed file missing from its folder, or a `users/` or `mod/` file the list does not name, is
not compared; with `listing.json`, the kinds the daily data check never downloads are only counted ("never
downloaded, not compared"). Exit 0 means no unexpected difference and everything else compared, 1 unexpected
differences, 2 something was not compared (listed with the reason).

### Patching stored runs

`tools/patch_runs.py` changes listed run records without a rebuild: `seed-baseline`, `plan`, `apply`, `verify`,
`stamp`, `undo`, on a local copy (`--data`) or a bucket (`--bucket`, where writing also needs `--confirm-write`).
`plan` needs a `compare_runs.py --out` file from the current code and a baseline of raw uploads taken from a clean
comparison under the old parser. `verify` re-checks what players uploaded after `plan` instead of failing on it.
`stamp` and `undo` take the apply's `--journal`, and `undo` also puts back what `stamp` moved.
The commands and their rules are in the file's docstring.

### Checking numbers

`tools/daily_data_check.py` checks the live numbers. With no arguments (the 05:15 task) it judges the runs that are
new, changed or still failing, runs every site-wide rule over every run and compares every stored total. It checks
every run with every rule instead, and says why, when there is no baseline or a rule's hash moved (its code, or an
input or game data file it reads). `--all` does that by hand. `--changed` and `--runs` are for after a patch: they do
not open the files of other runs.

| Command | Checks |
| --- | --- |
| `python tools/daily_data_check.py` | new, changed and failing runs, all site-wide rules and stored totals |
| `... --all` | every run; stores the baseline of the runs that pass |
| `... --changed` | new and changed runs |
| `... --all --rules NAME ...` | every run, those rules only |
| `... --runs SLUG:TS ...` or `--runs-file FILE` (`--stage gamma`) | those runs |

- With no baseline the daily check and `--changed` check every run once and records the runs that pass.
- For each per-run rule the baseline stores the share of runs it could not judge. The check fails, naming the rule,
  when that share rises by more than 20 points, or the judged share drops under half of stored, over at least 20
  runs (the runs of small checks add up). Only a check of the rule over every run stores a share or clears a
  failure; it stays failing until such a check is back within the limit or `tools/not_judged_exceptions.json` has an entry
  `{"rule": ..., "share": highest allowed, "reason": ...}`. Until a complete full check has stored shares, the daily check runs one. See
  `tools/not_judged.py`.
- The baseline records each passing run. A failing run, and a failing total, is judged again next time. `--runs`
  leaves the baseline alone and writes `last_runs.json`, not `last.json`.
- `tools/patch_runs.py` `apply`, `stamp` and `undo` with `--bucket` start a `--runs` check of the runs they touched
  and do not wait for it. Any other tool that changes numbers can run the same command.
- Site totals, the pick and event totals, the player list, the co-op copies and the build-wide shop figures are
  checked by difference: stored per-run counts, less a changed run's old ones, plus its new ones.
- Every `--changed` and `--runs` report names the site-wide rules it did not check (`site-wide rules not checked:`), those run again
  and those carried as still failing, on a pass too.
- A failed stored total (not the shop figures `shop_replay`, `card_replay`, `shop_log` and `card_verdict`, which
  show as `not checked`) whose stored counts are out of date stays failing until it is compared and passes.
- A failure of a per-run rule that names no run and no known player holds no run back. It is listed on every scoped
  report with its count and date, and only an `--all` check that runs the rule and passes clears it.
- Rules with no scoped form are printed on every scoped run as `not run in scoped mode` with the time they took in the
  last full check. The daily check and `--all` run them. One that failed is the exception: it stays failing, listed with its
  finding count and the date it was last judged, and is run over every run again only when its code, its inputs or
  any downloaded file (or vote count) changes (or the game source, for `game_values` and `debuff_list`), or with
  `--all`.
- A `--runs --stage gamma` check has no stored counts, so the totals are reported as out of scope.
- When a rule's own code changes, the output names it: older runs have not been checked by it until
  `--all --rules NAME` passes.
- Under pytest the check refuses to start without a made-up client and temporary folders.

Rule code hashes are kept in `local_data/daily_data_check/rule_parts.json` while no Python or input file
changes; a check of every run works them out again.

Memory: after waiting for the daily tests and any deploy, the check reads the free commit memory. A check of every
run needs about 8 GB with one worker and 0.2 GB for each further one; any other check needs 3.5 GB and 0.5 GB for
each further one. It uses as many of its 6 workers as fit, and fails with the free and needed amounts when not even
one fits. A crash is logged with its traceback as file, line and function only.

The code is `tools/scoped_check.py`.

### Checking published numbers

`python tools/check_published.py --data DIR` compares what a published copy shows with the game's run files
and the mod's event logs, one line per rule. Without `--rule` it runs everything; `--rule NAME` (repeatable)
runs only those rules and the ones they rely on. It also takes `--since YYYY-MM-DD` and `--out FILE`. `DIR` holds
`raw/<account>/`, `ids/` and `users/`, and is only read. With no `listing.json` in it, the rules of the nightly files fail.
Exit 1 means a failure with no written exception or
known mistake, or a rule that crashed or ran out of time. Every finding is in `local_data/check_published.json`. `--diff OLD NEW` lists each value that differs between
two published copies. The `answer_key` rule compares 22 runs of one public profile, read by hand
(`tools/answer_key.json`), with what is published for them. A rule that checked nothing also exits 1. For game data it reads, from the checkout it
runs in, the game-build snapshots in `game_builds/` (required) with `tools/game_builds_policy.json`,
`tools/retired_ids.json` and `event_catalog.json`. It reads relic rarities for shop prices from
`relic_data.json`; without that file shop prices are not judged.

The `damage_owner` rule works out from the log which player dealt each multiplayer fight's HP, including
damage with no dealer such as Poison and Doom, and fails on a different published figure or on HP left
unowned for no known reason. It judges only profiles parsed by version 35 or later (`CHECK_OWNER_PARSER`
overrides that for a trial on rebuilt local data).

The relic rules judge only profiles parsed by version 34 or later:

- `relics_obtained`: every relic the run file says was obtained on a floor is exactly one picked row.
- `relics_afford`: a shop relic counted as bought was paid for, and one the player could not pay for is not
  offered. A relic obtained in a shop but missing from a non-empty `bought_relics` was handed over, not bought.
  Each relic the run file leaves unpicked on a shop shelf is exactly one unpicked row, and there are no others.
  A game relic on a shelf with no known price fails; another mod's relic is not judged.
  A purchase under the lowest price on a build before v0.100.0 is a known exception.
- `relics_vote`: a multiplayer chest offers a choice only when the mod logged the vote.

The `site_totals` count treats an Ancient with a single relic on record as the site does: the relic counts as
obtained, with no offer.

The `floor_cards` rule compares the cards the run page shows as joining the deck on each floor with what the
run file lists there (`cards_gained` and transform results). The starting deck on floor 1 is allowed.

**Turn records.** The most cards, energy and block in one turn are recounted from the event log, and the fight
and turn must match too (any turn that ties). A turn is the player's own turn number. Block counts for the player
whose card gave it. A card paid for with no play in that turn counts once per payment. The site publishes the
final version of a solo fight with an undone turn (see `docs/architecture.md`), which this check does not rebuild, so it
judges such a fight on what any correct final version must hold: the fight's turns equal the run file's `turns_taken`,
energy gained less energy spent equals the energy left at the end of each turn, and no figure is larger than the raw log
holds. A figure or record it can't judge that way is listed, neither passed nor failed. `energy_balance` proves that for every seat the opening energy, the gains and the payments
give the energy level the log shows, and in co-op that the seats add up to the party total. The losses the log
does not write are named: Void, Bread, Amnesia, a co-op death and a play with no payment. Any other gap fails and
names the run, fight, turn and gap. `energy_gained` checks each fight row's figure the same way. A co-op log with
no seat numbers is not judged. One written exception: a single run whose log has neither the payment nor the play
of some cards is excused in `cards_in_turn` and `energy_balance`. A rise with nothing logged, in a fight with
no other sign of an undo, is listed after the ledger lines without failing.

**Only what a branch changed.** `python tools/check_published.py --data DIR --changed origin/main` runs the rules
whose `needs` list a file that differs from the merge base, uncommitted and new files included. Add `--list` to
print the choice and why without running. A change to the checks, or to a file no rule lists, runs every rule.
Docs, tests and images run none. It fails after 120 s (`--budget SECONDS`, 0 for no limit).

Git cannot tell when ignored game data changes, so the daily data check stores a hash of each ignored file the
rules read (`local_data/daily_data_check/input_hashes.json`). A file that differs from its hash, or has none,
counts as changed. Rules that read stored records prove nothing about the branch unless every profile in `DIR`
was built by its parser version. Otherwise they are listed as `not exercised: rebuild first` and the exit code is 1.

**Rules in `tools/number_checks/`.** `check_published.py` runs these beside its own:

| Module | Compares |
| --- | --- |
| `run_file.py` | each run's figures with the game's run file |
| `mod_log.py` | each run's figures with the mod's event log |
| `site_files.py` | the site-wide files, the mod pack, seed and co-op files and feedback counts with a recount |
| `leftovers.py` | run marks, upload copies and player files with a recount |
| `page.py`, `page_run.py`, `page_tables.py`, `page_partners.py` | figures the pages work out in the browser (their JavaScript run under node) with a recount |
| `game_data.py` | the game values the site shows with the game source |
| `coverage.py` | every published number with `registry.json`, so a new one with no entry fails |

Rules take their expected value from the run file, the log or the game source, not from the code that published it.
A rule can report these besides pass and fail:

- **Known mistake on the site:** a traced mistake that is still to be fixed (`faults` on the rule). The row is not
  passed and does not fail. When the mistake is fixed, remove its entry from the rule. The daily check's log says
  when one is no longer seen.
- **Exception:** a difference that is not a mistake (`exceptions` on the rule).
- **Not judged:** the source cannot prove the figure either way. It is listed with the reason.
- **Skipped:** the rule could not run at all (no node, no `votes.json`). It is listed with the reason.

**Adding a rule for a new number.**

1. Add a `Rule` (see `base.py`) to the `RULES` of the matching module. A new module also goes in `MODULES` in
   `registry.py`.
2. Set `needs`: every repo path the number comes from, so `--changed` selects the rule.
3. Set `least`: the fewest items it must check on full data, about 80% of what full data gives.
4. Set `relies` if its pass only counts when other rules pass in full.
5. Add `faults` or `exceptions` only as a reason with a narrow, tested condition that identifies the row.
6. Add a planted-mistake test for each figure the rule covers, in `tools/test_number_checks_<module>.py`: a
   made-up case passes, then one published value is changed and the rule must fail.
7. Name the rule in `registry.json` under `fields` (or give the reason nothing can prove the number). Without an
   entry for a new published number, the `field_coverage` rule fails.

A figure that exists only on a page (worked out in the browser, in no published file) is invisible to
`coverage.py`. List it by hand under `figures` in `registry.json`, with its rules or a reason.

**Peak damage.** `peak_damage` works out from the log the uploader's best turn and its parts, own and pet hits plus
the losses no dealer is named for, without `records.py`. The number, the turn and the parts must match, the parts must add
up, and it is left out when damage nobody can be named for could change it. A solo fight's HP removed must also equal the
fight row's `removed`. The peak's dealt and overkill and `overkillTotal` (own and pet) must match too, and a run with a log
that proves a peak must have `records`. Doom losses are checked against the log's own `doom` events. No other loss has an
independent record: which HP drops count, and Judgement and unexplained losses, come from `fight_hp.read()`, which
`records.py` also uses, so a mistake there passes. A fight with an undone turn is judged only as far as the other fights bound it. Profiles parsed
before `PEAK_PARSER` are not judged (`CHECK_PEAK_PARSER` overrides it for a trial).

**Daily data check.** `tools/daily_data_check.py` runs the check above on the live data once a day (what it judges is under Checking numbers): read-only AWS,
only the files the check reads, through the S3 cache. That covers the runs, profile summaries, site-wide `users/_*`
files, seed and co-op files and the mod pack. It also writes `listing.json` (when each `users/`, `raw/` and `mod/`
key last changed; it names private folders and stays in the scratch data folder) and `votes.json` (the live
feedback table's counters and row counts, with no player, name or text). If the table can't be read, the `votes`
rule is skipped and the rest runs. It waits for the daily test run and for a deploy to end. In a check of every run the rules
share a 10 minute limit; a rule over 30 s is named as slow without an alert. The log (`<date>.log`, the last 14)
and `last.json` are in the repo folder's `local_data/daily_data_check/`. It shows a popup for:

- a new failure: not a known mistake, and not covered by `tools/daily_data_check_accepted.json` (rule, version,
  field, reason)
- a skipped or crashed rule
- a rule that checked nothing, or fewer items than its `least`
- rules unfinished after 10 minutes
- a check that cannot finish, or a previous one that did not
- the upload tester's account (`uploadchecktest`) being in the live data

Event counts are compared with the log the site keeps (the publishable copy
with the most events, the later on a tie). A figure that differs is listed as published from a shorter copy, not
failed, only when one copy with `records.events` public events, fewer than the kept log's, gives both turn records
and the page's note. `log_coverage` fails when a run with records has a fight its log lacks or cut off (worked out
from the log, not from `logCut`) and the page does not treat the run as partial, or the reverse; the report counts
runs lacking a fight by mod version. The same set of failures pops up once. Install the task only once the check passes. A deliberate change to a published field
updates `tools/answer_key.json` in the same commit. `tools/install_daily_data_check.ps1` registers the
05:15 task, after the nightly files are built (`-DryRun`, `-Remove`), which runs from the daily tests worktree.

### Reading the morning digest

    python tools/read_digest.py [--latest] [--all] [--rebuild]

Read-only. Prints today's digest email from its private copy in the data bucket (status first: OK, MISSING,
INCOMPLETE or UNREADABLE; exit code 0 only for OK), then the last number check result. `--latest` prints the
newest copy when today's is missing; `--all` prints every copy held, newest first; `--rebuild` adds the uploads part built again, labelled as not what was
sent. The copy holds player names and feedback comments and lasts about 8 to 9
days, no guaranteed maximum. Deleting a profile or a comment does not remove it from earlier copies. Tests:
`tools/test_read_digest.py`.

### Reading raw uploads and telemetry from S3

Analysis scripts read `raw/` and `telemetry/` through `tools/s3_cache.py`, never straight from S3 on every
run. Those objects are written once under their own keys, so a local copy stays valid. Each run makes one
live listing of the prefix, compares ETag and size, downloads only new or changed keys, and deletes cached
files that left the bucket (erased uploads disappear this way). `sync(prefix, want=...)` takes an optional
test on the key: only wanted keys are downloaded and returned, while deletion still follows the full listing,
so a live key outside `want` keeps its file. `tools/log_health_report.py` uses it to fetch only the recent mod
uploads, and prints the cache's one-line count to stderr. Two processes may sync at once; a file replace that
Windows refuses because the other process has it open is retried briefly. Frequently changing prefixes (`users/`,
stats, indexes) are refused. `CachedStore` wraps `handler.S3Store` for tools written against it.

The cache lives in `E:\GitHub repos\smst-s3-cache\<stage>\<key>` (a sibling of the main checkout,
whichever worktree or drive the tool runs from, outside git; override with `SMST_S3_CACHE`). It is bulk data: keep it on E:, never C:. Deploy-time rebuild tools keep
reading live data, but `rebuild_profiles.py --measured` lists a player's `telemetry/<id>/` once and only
fetches the logs that exist, instead of asking for one per stored run.

The rebuild tools and data snapshots use a second cache, `tools/blob_cache.py` (default
`smst-s3-cache\blobs` beside the main checkout; override with `SMS_BLOB_CACHE`). It keeps what the tools
download and what they write. An object is served from it when a listing shows it unchanged, or a
GET conditional on its ETag says so (no download).

The two caches share downloads. `s3_cache.py` copies an object the blob cache holds at the listed ETag
and size, and what it downloads from a data bucket it also keeps in the blob cache, with headers and
metadata. A store behind `blob_cache.attach` without `revalidate` also reads `raw/` and `telemetry/` from
the `<stage>` folder; with `revalidate` it asks S3 about every read, except that a folder passed in
explicitly (`patch_runs.py`) is still read. A key a sync finds gone from the bucket is removed from the
blob cache too.

`python tools/install_s3_ledger.py` puts `tools/s3_ledger.py` into `infra\.venv` (the daily data check
does this itself when the copy is missing or differs). Each whole GetObject on
the two data buckets is then recorded (time, script, bucket, key, ETag, LastModified, size; no contents)
in `smst-s3-cache\s3_downloads.sqlite`. The daily data check fails when two or more downloads made in the
last two days have the same bucket, key, ETag and LastModified, or when it cannot install the copy. Downloads older than that are not counted, and neither are
`analytics/deploy/` markers, `builds/registry.json` or `users/_fight-demand.json.gz`.
Tests: `infra/tests/test_pc_downloads.py`.

`python tools/adopt_local_copies.py [--dry-run] [--from FOLDER ...]` puts files this PC already has
into the blob cache without downloading any object: both data buckets are listed, a local file of the
same size and MD5 is matched by content, and one HEAD supplies headers, metadata and LastModified. It
prints per bucket what is held, adopted and still to fetch. Tests: `infra/tests/test_adopt_local_copies.py`.

`tools/data_backup.py take prod` snapshots a data bucket (`raw/` listed only) under
`D:\SlayMyStats\backups`, downloading only what changed since the cache saw it. `verify <snapshot>`
re-hashes it and `export <snapshot> --to <folder>` copies it out. Read-only on S3.

`infra/tests/test_s3_reads_guard.py` fails when a tool under `tools/` gains a new S3 read that is not
listed there with its reason.

### Auditing recent uploads

    infra\.venv\Scripts\python.exe tools/uploads_audit.py [--since 24h] [--until <ISO>] [--release <ISO>=<sha>]

Read-only. One table of the live uploads in the window by release, route and mod version (saved, held,
refused, failed), then a flag for each wrong hold, unprocessed upload, error, or saved run missing its fight
log, turn figures, records, shop data, help, maps or mod list. The module docstring says what "missing"
means. Tests: `tools/test_uploads_audit.py`.

### Checking prod's health

    infra\.venv\Scripts\python.exe tools/prod_check.py [--since 24h] [--json]
    infra\.venv\Scripts\python.exe tools/prod_check.py --against before.json [--json]

One read-only command, ten fixed numbered checks, each with PASS / FAIL / SKIP and one line of evidence:
the deployed version against `origin/main`, the site, alarm states, alarm history
(every move to ALARM and every SNS action, sent or failed), the SNS alert topic's counts, Lambda
errors and throttles, a scan of every log group for failures, upload stall reports, mod and site upload
counts against the refusal alarms' thresholds, and the hourly build watch's last run. It uses profile
`sms-claude` (`AWS_PROFILE` overrides; credentials in the environment win over the profile) and exits 0 only when nothing failed. Only the live site is checked. The summary says how many checks ran of the ten expected, and a dropped check
fails the run. A check that crashes is that check's FAIL. Tests: `tools/test_prod_check.py`.

`--against` compares with an earlier `--json` report (save one before a release); the window starts at that
report's time. State checks (versions, site, alarms now, build watch) report NEW only for items that were not
failing before, and print the rest as still failing. Event checks (the others) report anything that happens in
the new window as NEW. A check that had a verdict before and now SKIPs or crashes, or a missing or unusable
before report, is COULD NOT CHECK. Exit 0 nothing new, 1 something NEW, 2 could not check and nothing NEW.

### Releasing

    infra\.venv\Scripts\python.exe tools/golive.py <branch>...
    infra\.venv\Scripts\python.exe tools/golive.py undo

There is no test site, queue or approval. Push the branch, then `golive.py`:

1. merges the pushed branches onto `origin/main` in `../<repo>-release` (a conflict stops it with nothing pushed),
2. pushes `main`, then has `tools/deploy.py` build and deploy that commit live,
3. asks live whether uploads answer and pages load.

Broken uploads put the previous version back by itself. A broken page is only reported. It stops only on a merge
conflict, a refused push, or a build or AWS failure. `undo` puts back what was live before the last release. Putting
back is a new commit on `main` with the old files, so a branch taken out this way needs that commit reverted to go in
again. The run is detached from the shell: if the command is killed, run it again to follow it.

After going live, golive runs `tools/page_check.py` on the touched pages. It only reports (pages that
break, scroll sideways or cut off a name). Run `python tools/page_check.py` before a release to check
the local build.

golive then starts `tools/upload_watch.py` (also after a successful `undo` or automatic put-back, and when a deploy
did not finish but live serves the new commit), which looks for a real mod upload and a
real website upload of the live release: a hidden process that reads prod's upload results and `build.json` every
5 minutes until both are proven, the live release changes, or 24 hours pass. It only reads, never delays or stops a
release, and pops up only for a failed upload, three failed reads in a row or a crash of the watch. Uploads with
nothing accepted are routine and only counted, unless a route has three and no proven upload. The next release prints what it found;
`python tools/upload_watch.py --status` shows it any time (state in `local_data/upload_watch/`). The morning digest
carries the same line, from the same rules (`infra/lambda/ingest/release_proof.py`).

### Deploying

`tools/golive.py` runs `tools/deploy.py` for you. The hooks and the guard around it:

A plain `git push` of `main` runs `tools/deploy.py --pre-push` and is refused with `use: python tools/golive.py <branch>`.
Claude's `.claude/settings.json` also registers `tools/claude_push_guard.py`, which blocks `git push` to `main` or
`gamma` and direct `tools/deploy.py` deploys. It reads the repo from the command (`git -C`, a preceding `cd`) or the
cwd, resolves a bare push through `@{push}` then `@{upstream}`, looks inside `pwsh -c`/`bash -c`/`cmd /c` strings, and
only acts on slay-my-stats repos. For sessions started in the parent folder, run `python tools/ship.py --install-guard`
once (an owner step, again after the guard changes): it copies the guard to `~/.claude/hooks/` and merges its hook and
env from `tools/claude_settings_parent.json` into that folder's `.claude/settings.json`. The hook is a guard against
mistakes, not a lock. `SKIP_DEPLOY=1` is for humans.

Under `DEPLOY_NONINTERACTIVE=1` (golive.py sets it) or `CLAUDECODE=1` every y/N in `tools/deploy.py` exits 2 at once and
prints the command that answers it, instead of waiting on a console.

Before any of that, every push (any branch or tag, `SKIP_DEPLOY` included) runs `tools/check_pushed_history.py` on
the new commits only: it refuses one whose message or added lines hold a quoted, dated or attributed remark, one that
adds a local-only steering file, and one listed in `<git common dir>/superseded-commits.txt` (history that was
rewritten; move the branch onto its `refs/rewritten/<branch>` twin and push again).

Every worktree shares one `core.hooksPath`, which can point at a checkout sitting on an old branch. `python
tools/install_shared_hooks.py` (run it again after main changes the guard; `--offline` uses the cached `origin/main`,
`--uninstall` undoes it) copies the pushed-history guard and the pull-main logic from `origin/main` into
`<git common dir>/shared-hooks/` and points `core.hooksPath` there. The branch-specific hooks keep running from the
folder `core.hooksPath` held before (the delegate), so a pre-push there may repeat the history check. It needs
`<git common dir>/old-history-shas.txt`. Pointing `core.hooksPath` at `githooks` by hand bypasses the shared hooks:
the branch hooks then print `SHARED HOOKS NOT ACTIVE` and a push is refused. The wrappers set `SHARED_HOOKS=1` for
the branch hooks they run.

The upload sends changed art, then the changed site files that pages point to, then HTML and
`asset-manifest.json`, then `build.json`, so a page is never live before its files. Before prod uploads a site
file that keeps its name, its path is written to `slay-my-stats-prod-pending-invalidation` in the git directory,
and the file is removed only once the invalidation succeeds. If a deploy dies in between, run it again: the next
prod deploy invalidates those paths too, although it uploads nothing for them. Gamma keeps no record.

Any change to `run.py` or the handler shows up in `cdk diff` as new code for the Lambdas, since they bundle
both, along with `measured.py`, `tools/power_curve/derive_telemetry.py` and `fight_hp.py`, a card-cost table cut from your local
`card_data.json`, and the known IDs cut from it and `relic_data.json` (so synth needs the game data; without it
the energy chart's Card cost line is flat and no run is held). To push without validating or deploying, use `SKIP_DEPLOY=1 git push`.

After the stack step, the deploy sends the ingest Function URL an empty POST. The function answers 404 (nothing
is served at its root), and anything under 500 passes; a 5xx, or no answer, stops the deploy before the site goes up.
That is what a bundle that crashes on import looks like (a 502 for every upload from the mod), and the
tests alone can't see it, since they import the code from the repo rather than from the Lambda's flat layout.
After the site goes up, `tools/smoke_site.py` loads it as a visitor would, retrying for four minutes while
CloudFront finishes invalidating (the first 1,000 invalidated paths a month are free): the pages answer, every script
and stylesheet is served with the right type, nothing that blocks rendering comes from another host, and
`catalog.json` parses. Run it by hand with
`python tools/smoke_site.py [host] [--player slug]`.

Every step is timed. When a deploy ends, passed or failed, it prints a table (step, status of ok, failed,
warned or skipped, time, note; then the total) and appends one JSON line to `local_data/deploy-timings.jsonl`
in the main checkout: stage, commit, whether it came from a "commit export", a "clean working tree" or a "dirty working tree", the total,
the failed step and each step's seconds. The cdk synthesis time (which includes bundling the Lambda layers) is
listed under the cdk step that ran it. The rebuild gate says why a profile rebuild did or didn't run. A problem
writing the log only warns. A profile rebuild (`rebuild_profiles.py`) names any profile that still failed by
slug, never by Steam ID. A player who never had a profile (no `ids/` record, no run accepted) never fails a
rebuild, broken uploads included: they are skipped and counted, with the runs and uploads left out counted by
reason (`refused` by rule, `broken <exception class>`, `unreadable`), also under `--dry-run`. A player who should
have a profile (an `ids/` record, an existing profile or accepted runs) and gets none still fails. S3 clients retry InternalError and SlowDown with backoff (eight attempts) first.

A push builds the pushed commit, not the checkout it is pushed from: `git archive` exports it to the main
checkout's `local_data/deploy-build/`, which borrows that checkout's ignored inputs (the infra venv,
`infra/cdk.context.json`, the art folders and game data) and is deleted afterwards. So you can push from any
worktree, and no checkout needs to be clean or on that commit. By hand, `tools/deploy.py --ref origin/main` does the same; without `--ref` it deploys the working tree as it is.

One deploy runs at a time, of any stack, across every checkout and worktree: each takes
`slay-my-stats-deploy.lock` in the git directory, and a second one stops and names the holder, its commit and
when it started. `tools/deploy.py --lock-status` shows it. A deploy killed part-way (a closed terminal) leaves
the lock behind; once nothing is still deploying, `tools/deploy.py --break-lock` clears it.

Set up once, outside CDK:

- the Route 53 hosted zone and the ACM certificate in us-east-1, with their IDs in `infra/cdk.context.json`
  (ignored by git), next to the address failed uploads are emailed to:
  `{"certificateArn": "arn:aws:acm:us-east-1:…", "hostedZoneId": "Z…", "alertEmail": "you@example.com"}`.
  After the first deploy with it, click the confirmation link AWS emails there;
- `"originVerifySecret"` in the same file, a random 64-character hex string. CloudFront sends it to the
  ingest Lambda, which only trusts the viewer address CloudFront reports when the secret matches;
- the Steam Web API key: `aws ssm put-parameter --name /slay-my-stats/steam-api-key --type SecureString`;
- the session key, a random 64-character hex string: `aws ssm put-parameter --name /slay-my-stats/session-key --type SecureString`;
- `cdk bootstrap` for the account and region.

### Feedback

Production shows a **Feedback** button to everyone; signed out, it leads to the Steam sign-in. The 8 AM digest email
carries the new notes, and on Mondays the weekly counts. Signed-in players can read every note on the **Feedback** page
(`/feedback`) and reply to one. Set `"ownerSteamId"` in the ignored `infra/cdk.context.json` to your own id: only it can
resolve, reopen or backlog notes. See [gamma-feedback.md](gamma-feedback.md).

### Where the build watch runs from

The task "SlayMyStats build watch" runs `tools/build_watch.py` from its own worktree, `E:\GitHub repos\smst-watch`, so it
runs a current `main` instead of whatever the repo folder has checked out. It borrows two things from the repo folder:
the Python (`infra\.venv\Scripts\pythonw.exe`) and the git-ignored `game_builds/` snapshots (`--data-root` defaults to the
repo folder). Its state and alert log are `local_data\build_watch\` inside the worktree (copied across from the previous
worktree, so builds it already covered are not alerted again).

Keep it current: from `smst-watch`, `git fetch origin` then `git checkout --detach origin/main` (a detached checkout; never
commit there). The watch's own code does not update itself.

To check without writing anything:

```powershell
& 'E:\GitHub repos\slay-my-stats\infra\.venv\Scripts\python.exe' 'E:\GitHub repos\smst-watch\tools\build_watch.py' --dry-run --no-popup
```

It should report the installed build as `covered`.

Undo (back to the earlier worktree `E:\GitHub repos\smst-buildwatch`, which keeps its own state):

```powershell
$a = New-ScheduledTaskAction -Execute 'E:\GitHub repos\smst-buildwatch\infra\.venv\Scripts\pythonw.exe' `
  -Argument '"E:\GitHub repos\smst-buildwatch\tools\build_watch.py"' -WorkingDirectory 'E:\GitHub repos\smst-buildwatch'
Set-ScheduledTask -TaskName 'SlayMyStats build watch' -Action $a
```

or point the task at the repo folder, as `tools/install_build_watch.ps1` does by default, by running that script. The
trigger (hourly) is not changed by either.
