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
are in. A release runs the same selection once, on the final merged commit. The full suite is never the default: it
takes `--all --reason "..."` (`release.py run --all-tests "..."` for a release), for a change that really does affect
everything, and the reason is printed in the log.

A `--changed` run that picks more than a third of the test files stops before starting and prints why. Give
`--reason "<why>"`, or set `SMST_TESTS_REASON` for `release.py run`.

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

**Progress records.** A test run, `release.py run` and `release.py ready` (or `requeue`) record what they are doing in `progress/` under the shared git
folder (`SMS_PROGRESS_DIR` overrides it), through `tools/progress.py`. Read the status with `python tools/work_status.py` (`--watch` waits for news). Each job has a snapshot
(`<kind>-<pid>-<start>.json`: step, done of total, failures, what it waits for and since when, expected seconds, how it
ended) and a journal (`.jsonl`). `history.jsonl` gets one row per finished job. A job with no `ended` whose process is
gone died without saying so. Files of jobs ended or dead for 7 days are removed. Child runs, `--root` elsewhere,
`--lock-dir`, `--calibrate` and `--list` record nothing. A recording failure prints one warning and changes nothing
else. A `ready` record names its step and why the branch did not get into the queue.
Deploys keep their own record (`::step` lines and `deploy-timings.jsonl`).

A test run's usual time comes from the last 10 green test runs whose estimate was within a factor of 3 of this run's:
their median preflight, plus this run's estimate times the median of their testing time over estimate, with waits for
a turn left out of both. With fewer than 3 such runs it is "not recorded" and no run is called stuck for
being slow.
While a release is ready for prod, the status says what `release.py waiting` recorded, and the watch says it once
when it is set or changed instead of repeating that the release is still waiting.

A plain run leaves two groups out unless what differs from `--base COMMIT` (default `origin/main`, uncommitted files
included) selects them:

- tests of the workflow tools (`TOOL_TESTS` in `tools/select_tests.py`: ship, release and the release run, the data
  refresh queue, the runner and its lock, the git hooks, worktree removal, `whats_at`);
- finished-study tests in `tools/power_curve/` (all but `STUDY_KEPT`: `derive_telemetry`, `fight_demand`,
  `real_runs`, `data_coverage`).

They are selected as under `--changed`, so a diff that cannot be read, or a file that cannot be classified, runs
everything, and so does a base that does not resolve (the run says so). The summary says how many files were left out
and names the base, with the file names on the next line. `--all` runs them too; `--files`, `--calibrate` and `--update-*` always work on the full set.

Once prod has moved `main` to the release commit, the diff against `origin/main` is empty, so pass the commit prod was
on before: `tools/run_tests.py --base <sha>`. A run whose HEAD is the base with nothing uncommitted warns that nothing
can be selected. `--base` cannot be combined with `--changed`, which takes its own BASE.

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
(`E:\GitHub repos\smst-daily-tests`) to `origin/main` before it runs.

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
  checkout without them. A `NO RUN LOGS` line counts those skips per file and the result stays green. A release and the
  daily run copy the logs from the repo folder and do not pass without them.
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

**Daily data check.** `tools/daily_data_check.py` runs the check above on the live data once a day: read-only AWS,
only the files the check reads, through the S3 cache. That covers the runs, profile summaries, site-wide `users/_*`
files, seed and co-op files and the mod pack. It also writes `listing.json` (when each `users/`, `raw/` and `mod/`
key last changed; it names private folders and stays in the scratch data folder) and `votes.json` (the live
feedback table's counters and row counts, with no player, name or text). If the table can't be read, the `votes`
rule is skipped and the rest runs. It waits for the daily test run and for a deploy to end. All rules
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
runs lacking a fight by mod version. The same set of failures pops up once, and `release.py run` keeps printing a
warning that never blocks. Install the task only once the check passes. A deliberate change to a published field
updates `tools/answer_key.json` in the same commit. `tools/install_daily_data_check.ps1` registers the
05:15 task, after the nightly files are built (`-DryRun`, `-Remove`), which runs from the daily tests worktree.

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

The cache lives in `E:\GitHub repos\smst-s3-cache\<stage>\<key>` (a sibling of the repo, outside git;
override with `SMST_S3_CACHE`). It is bulk data: keep it on E:, never C:. Deploy-time rebuild tools keep
reading live data, but `rebuild_profiles.py --measured` lists a player's `telemetry/<id>/` once and only
fetches the logs that exist, instead of asking for one per stored run.

The rebuild tools and data snapshots use a second cache, `tools/blob_cache.py` (default
`smst-s3-cache\blobs` beside the checkout; override with `SMS_BLOB_CACHE`). It keeps what the tools
download and what they write. An object is served from it when a listing shows it unchanged, or a
GET conditional on its ETag says so (no download).

`tools/data_backup.py take <gamma|prod>` snapshots a data bucket (`raw/` listed only) under
`D:\SlayMyStats\backups`, downloading only what changed since the cache saw it. `verify <snapshot>`
re-hashes it and `export <snapshot> --to <folder>` copies it out. Read-only on S3.

`infra/tests/test_s3_reads_guard.py` fails when a tool under `tools/` gains a new S3 read that is not
listed there with its reason.

### Deploying

**Deploy with `tools/ship.py`**, not a hand-typed `git push`:

    infra\.venv\Scripts\python.exe tools/ship.py gamma
    infra\.venv\Scripts\python.exe tools/ship.py prod                    # prints the plan, exits 2
    infra\.venv\Scripts\python.exe tools/ship.py prod --confirm-prod <sha7>

It fetches, pins full commit IDs, and prints the commit and the merges riding along. gamma ships the
current HEAD. prod ships `origin/gamma` as a fast-forward of `origin/main` (it refuses when main has
commits gamma lacks, or when gamma hasn't passed that commit) and only runs with `--confirm-prod <sha7>`
matching the planned commit, so a stale approval can't ship a different commit. It sets the deploy flags
itself (`DEPLOY_YES`, `DEPLOY_NONINTERACTIVE=1`) and pushes `<sha>:refs/heads/<branch>` with
`--force-with-lease` on the pinned tip. A gamma ship whose commit lacks something already on `origin/gamma`
is refused, listing the commits it would drop; rebuild on the current `origin/gamma`, or pass `--allow-rewrite`
if dropping them is intended. The pre-push hook only validates (nothing goes live); once
`git ls-remote` shows the branch at that sha, ship.py runs `tools/deploy.py --shipped` on exactly that commit
(under the deploy lock; if the branch moved on it prints `stale: ...` and writes nothing). The full output goes to `local_data/deploy-logs/<stage>-<sha7>-<time>.log`
in the main checkout; every 30 s it prints which step it is in. A step over its budget (2x the p90 of its
successful runs on that stage, at least 120 s, or 300 s with under three runs) prints STALLED and writes
the one-line `local_data/deploy-logs/ALERT`; the deploy keeps going and ship.py stays attached. The exit
code is the push's, or the deploy's once the push landed. A push git rejects deploys nothing.

Under `DEPLOY_NONINTERACTIVE=1` (ship.py sets it) or `CLAUDECODE=1` (Claude Code sets it in every command it runs, wherever the session started) every y/N in
`tools/deploy.py` exits 2 at once and prints the command that answers it, instead of waiting on a console.
A human pushing by hand is unchanged: the prompt still reads the console. Claude's
`.claude/settings.json` also registers `tools/claude_push_guard.py`, which blocks `git push` to gamma or
main and direct `tools/deploy.py` deploys unless they go through ship.py. It reads the repo from the command (`git -C`, a preceding `cd`) or the cwd, resolves a bare push through `@{push}` then `@{upstream}`, looks inside `pwsh -c`/`bash -c`/`cmd /c` strings, and only acts on slay-my-stats repos. For sessions started in the parent folder, run `python tools/ship.py --install-guard` once (an owner step): it copies the guard to `~/.claude/hooks/` (ship.py checks that copy on every run: a copy that differs from `tools/claude_push_guard.py` stops it with "run: python tools/ship.py --install-guard", and a missing copy prints a one-line warning) and merges its hook and env from `tools/claude_settings_parent.json` into that folder's `.claude/settings.json`. `ship.py <stage> --redeploy <sha>` deploys a commit already on the branch again without pushing. A commit older than the branch tip prints ROLLBACK and needs `--rollback`. That hook is a guard against
mistakes, not a lock; the escape hatches (`DEPLOY_SKIP_GAMMA=1`, `SKIP_DEPLOY=1`) are for humans.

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

The mechanism underneath: `python tools/install_shared_hooks.py` (once per clone) makes every push of `main` or
`gamma` run `tools/deploy.py --pre-push`, which validates it (and refuses a push ship.py didn't start); then
ship.py runs the same tool on the accepted commit to deploy it ([gamma](#gamma) for `gamma`). The chart is the
whole sequence: the validation steps up to "validated", then the live ones:

```mermaid
flowchart TB
    push["tools/ship.py: git push (main or gamma)"] --> hook["githooks/pre-push<br/>(validation only)"]
    hook --> check{"fast-forward (main)?<br/>no other deploy holding the lock?"}
    check -- no --> abort["push aborted"]
    check -- yes --> export["export the pushed commit<br/>to local_data/deploy-build/"]
    export --> build["art, data, bundle and build checks<br/>build_site.py"] --> diff["cdk diff"]
    diff -- "changes" --> ask{"Deploy these<br/>infra changes? y/N<br/>(asked after the push landed)"}
    ask -- N --> abort2["deploy declined"]
    ask -- y --> deploy["cdk deploy"] --> smoke
    diff -- "no differences" --> smoke
    smoke{"ingest function answers an<br/>empty POST below 500?"} -- no --> abort3["push aborted"]
    smoke -- yes --> upload["Write build.json (commit, time, stage, dirty),<br/>then upload changed art and site files<br/>using the stage's art manifest<br/>and top-level S3 ETags<br/>(HTML and manifest after the rest, build.json last)"]
    upload --> inval["prod: CloudFront invalidation of the changed<br/>files that keep their name (/* past 10)"]
    inval --> visit{"tools/smoke_site.py: the site loads<br/>for a visitor, fast, with other hosts hanging?"}
    visit -- no --> abort4["deploy fails"]
    visit -- yes --> done["Deployed &lt;sha7&gt;."]
```

The validation keeps its `cdk diff` result and the synthesized assembly. The deploy after the push reuses them
(no second diff, no second synth) only if it is the same stage and commit, under 30 minutes old, with no deploy of
any stack since; otherwise it diffs afresh. Prod's validation diff always runs. Gamma deploys with
`--method=direct`.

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
CloudFront finishes invalidating (prod only; gamma caches nothing, and content-hashed files are new names, so
neither needs one; the first 1,000 invalidated paths a month are free across both stages): the pages answer, every script and stylesheet is served with the right type,
nothing that blocks rendering comes from another host, and `catalog.json` parses. With Playwright installed
(`pip install playwright`, `playwright install chromium`) it also opens the home page in Chromium with every
request to another host left hanging and fails unless content is on screen within two seconds; that is what a
slow CDN script looked like when Chart.js still came from jsdelivr. Without Playwright that step is skipped with
a note. On gamma, where the deploy mints a session, it also asks `POST /auth/upload` for one upload slot and
requires a presigned POST back (never used, so no run data is stored); with `SMS_SMOKE_BUCKET` set (the deploy sets
it) it reads that upload's private analytics note and fails if the viewer address is empty or one of CloudFront's own.
A check that could not run fails the smoke test (and the gamma deploy) as a `COULD NOT CHECK:` line: 429 `rate_limited` (the per-address hourly cap), 429 `cooldown` still there after one retry, or `SMS_SMOKE_BUCKET` set without boto3. When those are the only problems it stops at once instead of retrying. The deploy signs in as `gammaUploadCheckSteamId` when configured (not held to the per-address cap), else the first of `gammaAllowedSteamIds`. A `rate_limited` answer for an account that is held to the cap can also mean a broken origin-verify setting (every visitor sharing one CloudFront address): check `ORIGIN_VERIFY_SHA256`.
Run it by hand with `python tools/smoke_site.py [host] [--player slug] [--browser]`.

`tools/upload_check.py --expect-commit <sha>` is the fuller gamma check of the signed-in upload: it mints a
5-minute session cookie for a dedicated test Steam ID, uploads one fresh run the way the Upload page does, waits for
the result, finds the run on the profile, replays it (expecting 0 added, 1+ duplicates) and checks that a request
with no cookie (401) and one with another Origin (403) are refused with the exact answers. It runs only against
gamma, first checks that `/build.json` names the expected commit and that the test player is there, and exits 0
(proven), 1 (the site answered wrongly), 2 (not proven: rate limited, timed out, config or version marker missing) or 3
(not proven: the test player is missing on gamma, so nothing was uploaded; run `--seed`). Treat 2 and 3 as "not
checked", never as a pass. It needs `gammaUploadCheckSteamId` in the ignored `infra/cdk.context.json`, and that ID must
also
be in `gammaAllowedSteamIds`. Gamma's upload function gets the ID as `UPLOAD_CHECK_STEAM_ID` and does not hold it to
the 5 uploads an hour per address limit (it neither reads nor adds to that count). The 60 second cooldown per account
still applies, and prod never gets the setting. The synth fails if the ID is malformed, is a real account number or is
not in `gammaAllowedSteamIds`. The test ID is synthetic (a negative Steam account number), so it cannot be a real
player. Ingest asks Steam for a new player's name and answers 502 `steam_unreachable` when that fails, which it does
for this ID, so the test player must exist first: `tools/upload_check.py --seed` (AWS profile `sms-claude`, gamma's
data bucket only) writes the id record `ids/<id>.json.gz` and an empty profile `users/uploadchecktest.json.gz`
with the handler's own helpers, leaves anything already there alone, and does not touch the players index. The
default run stays HTTP-only and needs no AWS credentials. A check leaves a raw object, result files, month files, the
profile and a players-index entry for the test player on gamma. `--cleanup` lists them (dry run);
`--cleanup --yes` deletes them, and only objects holding the test ID, the test slug or an upload id found under the
test raw prefix; it also drops the test entry from the index, then puts the empty test player back as `--seed` does.
`--cleanup --remove-player --yes` removes the player for good. Site-wide stats the run added are not reverted. Prod is
not covered: its sign-in secret is not available to agents. A minted cookie skips
Steam's login and the step that issues the cookie, so neither is tested.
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

Production only deploys a commit that gamma has already deployed and passed: a successful gamma deploy of a
commit records it inside the git directory, and a prod deploy of any other commit stops and says to push to
gamma first. `DEPLOY_SKIP_GAMMA=1` overrides it for a hotfix.

A push builds the pushed commit, not the checkout it is pushed from: `git archive` exports it to the main
checkout's `local_data/deploy-build/`, which borrows that checkout's ignored inputs (the infra venv,
`infra/cdk.context.json`, the art folders and game data) and is deleted afterwards. So you can push from any
worktree, and no checkout needs to be clean or on that commit. By hand, `tools/deploy.py --stage gamma --ref
origin/gamma` does the same; without `--ref` it deploys the working tree as it is.

One deploy runs at a time, of either stage or any stack, across every checkout and worktree: each takes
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
- gamma's session key, a random string of at least 64 characters, in two places that must hold the same value: `"gammaSessionSecret"` in `infra/cdk.context.json` (CloudFront's gate checks the cookie with it and can't read Parameter Store) and `aws ssm put-parameter --name /slay-my-stats/gamma-session-key --type SecureString`. The gamma functions read the parameter and refuse to sign when its SHA-256 differs from the context key's;
- `cdk bootstrap` for the account and region.

### Checking prod's health

    infra\.venv\Scripts\python.exe tools/prod_check.py [--since 24h] [--json]
    infra\.venv\Scripts\python.exe tools/prod_check.py --against before.json [--json]

One read-only command, ten fixed numbered checks, each with PASS / FAIL / SKIP and one line of evidence:
deployed versions against `origin/main` and `origin/gamma`, the site, alarm states, alarm history
(every move to ALARM and every SNS action, sent or failed), the SNS alert topic's counts, Lambda
errors and throttles, a scan of every log group for failures, upload stall reports, mod and site upload
counts against the refusal alarms' thresholds, and the hourly build watch's last run. It uses profile
`sms-claude` (`AWS_PROFILE` overrides; credentials in the environment win over the profile) and exits 0 only when nothing failed. Prod problems fail the
run; gamma's are notes. The summary says how many checks ran of the ten expected, and a dropped check
fails the run. A check that crashes is that check's FAIL. Tests: `tools/test_prod_check.py`.

`--against` compares with an earlier `--json` report (save one before a release); the window starts at that
report's time. State checks (versions, site, alarms now, build watch) report NEW only for items that were not
failing before, and print the rest as still failing. Event checks (the others) report anything that happens in
the new window as NEW. A check that had a verdict before and now SKIPs or crashes, or a missing or unusable
before report, is COULD NOT CHECK. Exit 0 nothing new, 1 something NEW, 2 could not check and nothing NEW.

### Releases

Feature work ends with `python tools/release.py ready <branch> --summary "..."` (the branch is pushed and cut from
`origin/main`); it never touches gamma or prod. One shipper, the project coordinator, runs
`python tools/release.py merge <branch>...`: in a worktree on a detached HEAD at `origin/gamma` it merges the
named branches and no others (with no names it lists the ready ones; conflicting or failing ones are bounced with a
reason, and the release is then invalid), so the release is a fast-forward of gamma and never rewrites it. Every
commit in `origin/main..<release tip>` must belong to a named branch: `merge` and `ship.py` refuse a leftover, such
as an earlier change still waiting on gamma (name it too) or a commit pushed straight to gamma (accept it with
`--also <sha>`). Then it ships with `ship.py gamma` from the release's worktree, verifies, and promotes gamma to prod. A second
`merge` while one runs is refused. `ship.py` refuses anything that is not the active release's tip, or a release
whose gamma base moved (merge again); for prod the owner approves that exact sha (`--confirm-prod <sha7>`), and a
subset is a new release. The queue lives in the git common dir (`release-queue.json`), never in a commit.
`python tools/release.py --help` has the whole workflow; `SHIP_ALLOW_ADHOC=1` skips the check for humans only.

A release that changes numbers (parser, log reading, stats layout or a page rule's code) needs the local number
check before it goes to gamma. From the release worktree:

```sh
python tools/number_check.py
```

It copies gamma's stored data (read only), rebuilds the copy with the checkout's code, runs
`release_data_check.py` on it and records the verdict with a digest of the rebuild inputs and of the code that makes
or checks numbers (the files the page rules list, and the checks; not the release tooling).
`release.py run` refuses such a release when there is no record, the check failed, or the digest differs from the
tip's. When `release_data_check.py` could not judge or ran out of time (exit 2 or 3), the record says unchecked,
and a person may accept it with `release.py waive number --reason "..."`. `--data <folder>` checks a copy already
downloaded.

#### The release command

`python tools/release.py run <branch>...` does a whole release with one stop: merge, intent check locally, ship
gamma with the tests (below) running alongside it,
upload check (only when the upload path changed; a change to `infra/tests/` alone does not count), the published
numbers check (below), then it writes
`output/releases/<release id>.md` (members,
checks, the full diff, and the resource lines of `cdk diff` when the stack, a Lambda input or the set of site pages
changed) and stops. Under the suite's line the file names the test files the suite left out, and without a `cdk diff` it says none was needed. That `cdk diff` (ended after 10 minutes, unchecked) runs in a clean export of the tip under `local_data/deploy-build-approval/`,
removed afterwards.
The `cdk diff` for that file starts after gamma and the upload check, beside what is left of the suite. A failed gamma intent check stops the release only after the suite has finished and its result is recorded.
`run --continue <sha7>` is the approval: it runs the prod check, ships prod, and compares the prod check with the one
from before. After an interruption, plain `run` carries on from what is already done (an `undo` release too), and
`run --dry-run` lists the steps. Exit codes: 0 done, 1 failed, 2 could not check, 3 waiting for approval.
`run` and `merge` start by reading the month's spend from the `slay-my-stats-kill-switch` budget
(`tools/spend_check.py`) and stop when that plus the release's estimated cost is over $2.10 (70% of $3), or when the
budget cannot be read. A rebuild and its backups are counted only when the release changes a file a rebuild reads.
`--spend-ok "<reason>"` goes on anyway and is logged in
`local_data/deploy-logs/spend-ok.log`. `undo`, a plain `run` of an undo release, `run --continue` and `--dry-run`
only warn.

A `run` (and a `ship.py` that deploys, called directly) is started apart from the shell that asked for it
(`tools/detach.py`), so a tool timeout or a closed shell does not stop it. The calling command only prints the run's
log and returns its exit code. The same command again (or plain `run`) follows a run that is still going, or gives
the result of one that finished after its caller was gone; a different command is refused while one goes. Ctrl+C is
passed on to the run. State and logs are in the main checkout's `local_data/detached/`. A WARNING that the shell's
job object refused breakaway (Claude Code's Bash tool does) means the run survives a killed command, but not the
whole app being ended.

When the upload check could not run, the stop leaves the test suite running and the next `run` uses its result; a
missing test player is not retried, and the stop names the `--seed` command.

A stage counts as live only when its deploy passed every step: `deploy.py` then writes `slay-my-stats-gamma-ok` or
`slay-my-stats-prod-ok` in the git common dir, and removes it when the next live deploy of that stage starts. A branch
readied again with new commits is merged into a new release. If prod's health cannot be read before shipping (a check
that crashes or SKIPs counts), nothing
ships to prod. If `main` already has the tip and there is no saved before-report, the prod comparison is unchecked.

Tests run once per release, on the final merged commit, after any test run already going. Every file belongs to a
check domain (`tools/check_domains.py`, by folder): `styling`, `page` and `docs` are light, the rest is `full`, and
full wins, and the upload path's site files are `full`. `ready` and `run` read the map of the commit being released.
`release.py run` runs `--release --changed` with the `origin/main` commit, so only the tests the release's changes
need run. `--all-tests "<reason>"` runs every test instead. The approval file says which ran (`scoped: <domains>` or
`full suite`).

After a small fix, the next `run` does not repeat every file that passed (`tools/carry.py`). A pass is carried only
on the same `origin/main` and the same game data, and only when nothing the test file reaches, through the whole import
chain or a file it names, has changed. A test that can open a file under a name built at run time always reruns. A
changed file no test can be linked to, or a change to how tests run, drops every pass. The approval file says how many
were carried. `release.py ready` also runs the tests of the modules the branch changed.
A file no domain owns is refused by `ready` and stops `run`: the coordinator maps it in that file. A branch that
changes a tool also runs the tool list guards (`GUARDS` in `tools/select_tests.py`) at `ready`. Output is in
`output/releases/<release id>.tests-<pid>.log`. The release worktree must have no uncommitted files when it starts, and one that gained any while
it ran leaves the result unchecked. If `run` is killed, or stops on the upload check, while the suite runs on, the next
`run` waits for it, or takes it as it is if it has finished, and reads the verdict from the log's last line
(`RESULT: green` or `RESULT: not green`); a suite that died without that line is started again; a suite still running for an
older tip is ended. Branches run only what they need. A failed or unchecked run stops before approval, cannot be
waived, and runs again on the next `run`. A release already on prod is never deployed again: every `run` of a release
that was approved checks prod still serves it with a recorded pass, and stops if not, naming the undo command (or, when
prod serves the tip without a pass, the `ship.py prod --redeploy` command first).

While a release waits for the go-ahead, `python tools/release.py waiting "<what>"` records what it waits for and
`release.py waiting --clear` removes it. A new release, a new tip or going to prod drops it by itself.

`ship.py prod` is refused without the approval file, a passing test run (below) and,
when the upload path changed, a passing upload check for
that tip, and the published numbers check where it applies. `release.py waive <upload|number|published|aws|prod> --reason "..."` accepts a check that could not run. The one failure it
accepts is a prod comparison whose new problems are all one-off events with every check read. It is for a person, not an agent. Nothing rolls prod back by itself: a new prod problem prints the two ways back.

#### Reporting progress

Whoever runs a release or a long test run watches it and posts its progress, then stops watching.

- Start, in the background, from your own checkout: `python tools/work_status.py --watch --state
  local_data/progress/<name>.json`. It exits with `UPDATE <id>` and a short status when something starts, finishes,
  fails or stalls, and at least every 15 minutes while work runs.
- Post what concerns your own work (it reports everything running on the machine), then start it again with
  `--ack <id>` added.
- Stop: when your work is done, end the watch and delete its state file.

#### What to check by hand

The release command does not do these. How many apply depends on the risk of the change.

Every release:

- Read the members in `output/releases/<release id>.md` and stop if one was not meant to ship. Do it again before
  `--continue`.
- Check that the ignored game data a deploy borrows from the main checkout has not changed since the gamma deploy. It
  is in no commit, so no diff shows it, and a change makes prod differ from the gamma build that was tested. If it
  changed, run `python tools/ship_live.py gamma --redeploy <release tip>` and repeat the gamma checks yourself
  (`python tools/release.py intent run gamma`, the changed pages, and the upload check if it applied): plain
  `release.py run` sees the same commit on gamma and skips them. `fight_demand.json` is the exception: every deploy replaces it with the
  live cutoffs. Art needs no check by hand, because a deploy refuses art that does not match
  `tools/art_manifest.json`.
- Look at every changed page, on gamma and then on prod, at desktop and phone width.
- Note the commit prod serves before you continue. It is the rollback target.

When nothing under `infra/` (its tests aside), no game data and none of `LAMBDA_INPUTS` in `tools/release_run.py`
(which includes `run.py`) changed, record each Lambda's `CodeSha256`, last change and a hash of its settings, and a hash of the data bucket's
event notifications (they start upload processing). Compare them after gamma and after prod: nothing should differ.
Never print the settings, which hold account ids.

When uploads, sign-in, stored player data, deletions or the stack change:

- Copy the data bucket first (gamma's before gamma, prod's right before prod), with each object's content type,
  encoding, cache header and metadata, and a hash of every file. A redeploy brings back code, never stored data. The
  copy holds player data, so keep it out of git (the ignored `local_data/`, or outside the repo). List `raw/` without
  copying it. Check afterwards that nothing in it changed, and explain anything missing (junk uploads are deleted on
  purpose).
- Prove the way back on gamma before `--continue`: `python tools/ship_live.py gamma --redeploy <previous sha>
  --rollback`, restore the copy and compare it with the bucket. Then plain `python tools/release.py run` puts the
  release back on gamma. Do not use `release.py undo` for this: it replaces the release, and the change cannot come
  back until the undo is on prod.
- After prod, watch for 30 minutes, or until a real upload arrives, and check its runs are in the player's stored
  months. The upload check only proves gamma. If nothing arrives in that time, say so; that is not a pass.

If `--continue` stops with "prod's health could not be read", nothing has shipped to prod. Run
`infra\.venv\Scripts\python.exe tools/prod_check.py` by itself and read its lines, not only the exit code (a SKIP
still exits 0, and a crashed check shows as a FAIL reading "check raised ..."). If all ten checks ran and none SKIPs or
crashes, it was a one-off, so repeat the same `--continue` once: the suite and gamma results still count. Look into
any FAIL first. If it stops again, find the cause.

#### Undoing a release

`python tools/release.py undo <branch>...` makes a new release that reverts the branch's merges (and the rest of its
`--with` group), then ships like any other: gamma, then prod. It looks at every release the branch was in. If it has
several merges on gamma and one is already on prod, `undo` refuses and lists them; pick with `--merge <sha7>`
(repeatable) or take `--all`. `--keep <branch>` takes another change waiting on gamma to prod in the same trip (with its
`--with` group). A change to `infra/lambda/`, `run.py` or `tools/rebuild_scope.py` needs `--data-ok "<reason>"`,
because undoing code does not restore stored player data. The intent check for an undo runs the undone branches' specs
the other way round: what they added must be gone. A queue entry becomes "undone" once the revert is on gamma. To bring
a change back, ship the undo to prod first, then on a new branch from `origin/main` run `git revert <revert sha>`
(printed by `undo`), fix, and `ready` that branch. A branch built from the old feature branch is refused, whatever its
name, because git counts those commits as already merged. Site only.

#### Checks on a clean export

A deploy builds a clean export of the commit, which lacks things a feature folder has (local data, the decompiled
game source). So `release.py ready` (site repo) runs the deploy's own checks on such an export of the pushed sha
first, and refuses it when they fail or give no verdict:

- the test gate (`check_tests`), when a `TEST_FILES` path changed since the merge base with `origin/gamma`;
- the browser checks `tools/ui_checks.py` selects for the files changed since then, on the export's build;
- always, the tests that scan the whole tree (`ALWAYS` in the commit's `tools/select_tests.py`), since any new file
  can break one. They need a git repository, which an export is not, so they run in a throwaway clone of
  the sha (`local_data/ready-builds/<sha7>-<pid>-tree`, the game data they read copied from the repo folder), with 4
  workers (2 beside browser checks) and no test-run turn. A failing test is named in the refusal; skipped tests are listed as not checked. A listed file that is missing, shows NO DATA, passes nothing or does not finish in time means the checks could not run, and it is named.

They run side by side, without the deploy lock and without writing a deploy stamp. Each run has its own folder,
`local_data/ready-builds/<sha7>-<pid>`, removed afterwards (folders left by dead runs are removed by the next one).
By hand: `python tools/release.py export-check [<ref>] [--base <ref>]`, exit 0 pass, 1 fail, 2 could not run.
A failed fetch or rating cutoffs
(`fight_demand.json`) too old to build with count as could not run. `RELEASE_SKIP_EXPORT_CHECKS=1` skips the step and
is for the owner only. It checks the branch alone, not the merged release, and leaves out
the deploy's art and game data checks, `cdk diff` and everything that needs AWS.

Each browser job (a check with its pages and window sizes) that passes on an export is recorded in the git common
dir (`slay-my-stats-ui-proof.json`, the newest 500). The gamma deploy does not run a job again when the same job
passed with the same committed files it depends on, ignored inputs (art and game data), local profiles and Python and
Playwright versions, within the last 7 days. A `.py` file counts only when building or checking the site can load it:
`tools/ui_closure.py` follows imports and file or module names from the build, the preview server, the checks and the
deploy, in the commit's own sources, wherever the file lives (the ingest Lambda included, since the preview server
serves it). A file there that does not parse, or a load by a name it does not spell out, means everything runs. Other
files count except `infra/`, `docs/`, `.md` and the tool pages under `tools/` that `NO_UI` in `tools/ui_checks.py`
names. Either kind is left out of a job when the `tools/ui_checks.py` selection places it only on other checks or other
pages; a file the selection ignores or does not know counts for every job. The ignored inputs and profiles are read before the export and again after the
checks; if they differ, nothing is recorded and the gamma UI baseline does not move. Borrowed folders (art
included) count by each file's path, size and modified time; one that can't be listed, or holds a directory
symlink, means everything runs. Anything else runs it, and the output says what was reused and why the rest was not. Failed and
could-not-run jobs are never recorded, nor is any run with a `DEPLOY_SKIP_*` check switch set. So a merge of branches
that only changed files a job does not depend on reuses that job's pass.

#### Published numbers check

`tools/release_data_check.py` runs the published-number rules on gamma's data, which the release's own code built,
beside the test suite. It reads AWS only and writes nothing under `local_data/`.

Gamma has no nightly job, so when the release rebuilt gamma's runs, `release.py run` first runs
`tools/build_showcase.py --write` from the release checkout (about 4 minutes), which refreshes what the job publishes
(showcase, fight demand, OP runs, Hall of Fame, mod snapshot) in gamma's bucket. If that fails, the run stops and the
check is left not run, with nothing to waive; running again retries both.

| The release | Rules | Workers, time limit |
|---|---|---|
| Rebuilds gamma's runs (its rebuild inputs differ from prod's marker, or prod was rolled back) | all | 5, 600 s |
| No rebuild, but changes a file a page rule lists | those page rules | 5, 180 s |
| Anything else | none | |

The answer is saved for the release tip, and `ship.py prod` is refused while it is missing or not passed. A failure
cannot be waived. When the check could not judge (sign-in expired, data never settled, a rebuild marker unreadable,
gamma not rebuilt, a rule skipped without
checking anything, the tool crashed), `release.py waive published --reason "..."` accepts it. A run out of time is tried once more
after the suite. After a release that rebuilt runs is live, the daily data check is started once.

Written exceptions, gamma only. Findings about the upload tester's account (`uploadchecktest`) are left out, because
its runs are made up; the tool prints how many of its runs that was. A rule that crashes on its data, or a whole-site
finding that does not have the account as its subject, still fails. `EXCEPTIONS` in the tool covers one other test
profile's "uploader not in the run" findings; remove it when that test data is deleted.

A row a rule could not judge does not fail the check. Every run prints `Not proven: N rows`, N being all such rows,
and the last line carries N. The `unjudged` list of `tools/release_data_check_accepted.json` holds a ceiling per rule
and reason (never per run or player). Rows over a ceiling, or with no entry, are listed as ones that would fail once
ceilings are enforced. They are report only because they were measured on prod's data and gamma's rebuilt data does
not stay within them; `ENFORCE_CEILINGS` in the tool turns them on. An entry:

```json
{"rule": "<rule>", "unjudged": "<reason as printed>", "rows": 0, "reason": "<why>"}
```

`rows` is the most rows allowed; `share` (0 to 1, of the rule's checked plus not judged rows) may be given instead.
The check prints every (rule, reason) with its count and share, so the entries can be written from its output.
`--data <folder>` runs the same judgement on data already downloaded, without AWS.

Rows where two sources differ, and rows whose cause the code does not settle, have entries marked `"open": true`,
capped at the measured share plus 1% of itself (under 50 rows also the count plus 2; the entry is over only when over
both). Those reasons are listed under `Not proven`. `tools/release_check_unjudged.py <full run log>` writes
[the classed list](release-check-unjudged.md). Lower a ceiling by editing its number. Raising one above the copy on
`origin/main` (or adding an entry) also needs a `"raised because"` field, which a test checks.

Gamma's own test data is listed in the same file under `accepted` (same format as the daily list). Rules
that cannot work on gamma are in `NOT_ON_GAMMA` with the reason. With all rules, each rule's `least` is scaled to
the runs gamma holds. All rules took 279 s on 23,066 gamma runs (50 s of it download).

A branch that changes the site also names the figures it adds or changes, under `numbers` in its intent file; see
`intent-checks/README.md`.

#### Intent checks

Regression checks and Q&A can all pass while the thing a branch was agreed to change never shipped, so every branch that
changes what visitors see also commits a short spec, `intent-checks/<slug>.json` (slug: the branch name with each run
of characters outside `a-z0-9` replaced by `-`). It states the user-visible delta as assertions; `tools/intent_check.py`
runs it in a real browser, in seconds. The same spec runs three times, and each run has to pass:

1. **Local**: `release.py ready` builds the branch in a disposable worktree and runs the spec, then builds `origin/main`
   and runs it again in baseline mode, where every expectation marked `"new": true` must fail (a spec the old build
   already passes proves nothing). The shipper repeats it on the release tip with `release.py intent run local`, from the
   release worktree, before `ship.py gamma`. A branch that touches no site build input (the list is `UI_PATHS` in
   `tools/intent_check.py`) needs no spec; one that does is refused at `ready` without a valid spec.
2. **Gamma** and 3. **prod**: `ship.py` runs `release.py intent run gamma|prod` after each deploy. It polls which commit the
   stage serves until it is the release tip (`--wait`, default 10 minutes), then runs every member's spec against it. Prod
   cannot ship without a passing gamma run for that tip. A prod failure never undoes the deploy: `release.py status`
   says so loudly until `release.py intent run prod` passes (it re-runs without redeploying).

Format (full schema and an example in `intent-checks/README.md`): `branch`, `summary`, `acceptance` (plain-language
criteria; `release.py status` prints them next to the checks that assert them, so the shipper compares what was agreed
with what is asserted), an optional `player` (a profile with the data the check needs, such as two or more characters),
and `checks`, each with a `path` (`{player}` is replaced), a required `ready_when` selector, optional `steps`
(`click`, `select`, `fill`, `wait_for`) and `expect` entries (`count`, `min`, `max`, `absent`, `visible`, `text`,
`attr`), at least one marked `"new": true`. A check may also set `patch_runs` to add a mod to the newest run in the
browser's copy of the data (see "Patched runs" in `intent-checks/README.md`).

A change whose visible effect comes from how a run is derived at ingest (numbers read from a stored event log) shows
nothing in a local run, because both builds serve the same stored profile. Such a spec sets `"rederive": true`: the
local runs (branch and baseline) then each re-derive a scratch copy of the player's profile with their own worktree's
code (under `D:\smst-intent-scratch`, removed afterwards) and serve that. A parser change also lists the timestamps of the
raw uploads to re-parse (`"reparse"`), so each side shows its own parse of those runs. Both keys change nothing on gamma and prod, and
a spec without them runs exactly as before; see "Re-derived data" and "Re-parsed uploads" in `intent-checks/README.md`. The gate code that runs
is the `tools/` of the checkout `release.py` is started from.

What to assert: the delta a user would see, not that the page still works. Element counts per mode, the per-character
cards for a named character with a player who has two or more, the legacy element gone, an exact piece of text.
Always give the check a positive loaded state (`ready_when`) before a negative assertion: an `absent` on a page that
never loaded passes for the wrong reason, so a page that never reaches its loaded state is inconclusive, never a pass.
The one exception to a single load: a stalled run-data download gets one retry (see "Stalled data downloads" in
`intent-checks/README.md`).
A typo in a key or operator fails at `ready`. Failures print the URL, selector, operator, expected and observed values;
screenshots of failures go to `output/intent/<release id or branch>/`.

### Gamma

`tools/deploy.py --stage gamma` deploys the same checkout to gamma.slay-my-stats.com: a second copy of the
stack, with its own buckets and upload function, for checking a change against real CloudFront before
production gets it. `python tools/ship.py gamma` pushes the `gamma` branch (leased; a push that would drop commits other sessions put on `origin/gamma` is refused unless `--allow-rewrite` is given) and deploys what git took; `ship.py prod` always deploys
production. `DEPLOY_YES=1` in the environment answers gamma's "Deploy these infra changes?" up front;
production only takes `DEPLOY_YES=prod` (anything else, `1` included, still asks, and the prompt reads the
console, so a push with nobody at it stalls there). It needs its own
certificate (for `gamma.slay-my-stats.com`, in us-east-1) and the hosted zone that subdomain is delegated to,
as `"gammaCertificateArn"` and `"gammaHostedZoneId"` in `infra/cdk.context.json`. Without those two the gamma
stack isn't built at all.

Gamma requires Steam sign-in. Only SteamID64 strings listed in `"gammaAllowedSteamIds"` in
`infra/cdk.context.json` can enter, for example `["76561198000000001"]`. Set `"gammaSessionSecret"`
to a cryptographically random secret (at least 64 characters; `python -c "import secrets; print(secrets.token_hex(32))"`).
Set `"ownerSteamId"` to your own id from that list: only it can resolve, reopen or backlog feedback notes.
Keep this ignored configuration and generated CDK templates private: the signing key is deployed in the
CloudFront function and login Lambda. Rotating it invalidates existing sessions.

Signed out, only page addresses are redirected to sign-in. A request for a file (`/app.js`,
`/wp-config.php`) or for anything under a dot-name (`/.git/config`, `/.env`) gets a 404 from
CloudFront itself, so a scanner's burst never reaches the login Lambda.

Visitors are redirected through Steam; a verified, allowed account receives a Secure, HttpOnly,
host-only cookie valid for 30 days. Site updates reuse the session while the cookie is valid and
the signing key and reviewer access are unchanged. CloudFront checks its signature, expiry and current
allowlist before serving pages, assets or profile data, including cached files. Upload endpoints independently
check the Steam account in the session or the mod's ticket, including direct Function URL calls.
Removing an account and redeploying revokes its access. Production stays public, with its own 30-day sign-in.
Gamma deploy smoke checks use a short-lived signed session from the same private configuration.

Signed-in reviewers get a **Feedback** button in the lower right, carrying the number of notes open on
the page. It opens one panel with a **New note** view — pin an element or region, or comment on the page,
with the exact page URL and the earlier notes for that target in front of you — and an **Inbox** view that
switches between This page and Whole site, groups notes into one bucket per page and per pinned element or
region, loads them 25 at a time, and offers search, an author filter, a +1 per person, resolve, reopen and a copy-ready report. Notes live
in the feedback table as `env=gamma`, reached through `/auth/feedback`. Production shows the same button to
everyone; signed out, it leads to the Steam sign-in, and its notes are `env=prod`. The 8 AM digest email carries
both stages' new notes, and on Mondays the weekly counts. Signed-in players can also read every note on the
**Feedback** page (`/feedback`, in the site bar between About and What's new), switch between Everyone and Mine,
and reply to a note (the admin can hide a reply, and any player can report one). The admin's notes and replies
carry a **Maintainer** tag, and a note waiting on its author's answer is tagged **Needs info**. A count on the site bar's
Feedback link and a red badge on the button show followed notes with new replies or a status change; clicking either opens them under New for you. See
[docs/gamma-feedback.md](docs/gamma-feedback.md).

### Publishing gamma to production

Run these in order, from the repo root. Each step says what you should see before going on.

1. **Sign in to AWS** (the deploy uses your session):

   ```sh
   aws login
   ```

2. **Check gamma is the build you looked at.** It should be clean, and the same as what is on gamma.slay-my-stats.com:

   ```sh
   git checkout gamma
   git status                        # nothing to commit (untracked notes are fine)
   git fetch origin
   git status -sb                    # "## gamma...origin/gamma", with no ahead or behind
   ```

   If it says ahead, push gamma first (`git push origin gamma`) and look at it again.

3. **See what is going out:**

   ```sh
   git log --oneline origin/main..gamma
   ```

   That is the list of changes production will get. If it is empty, there is nothing to publish.

4. **Run the tests:**

   ```sh
   infra\.venv\Scripts\python.exe -m unittest discover infra/tests
   ```

   It must end in `OK`.

5. **Bring `main` up to gamma.** This only moves forward:

   ```sh
   git checkout main
   git pull
   git merge --ff-only gamma
   ```

   If the merge refuses, `main` has a commit gamma doesn't. Go back (`git checkout gamma`), run
   `git merge main`, redeploy gamma, look at it again, and start over from step 2.

6. **Ship `main`.** The push is validated by the hook, then ship.py deploys it:

   ```sh
   infra\.venv\Scripts\python.exe tools/ship.py prod --confirm-prod <sha7>
   ```

   - If the stack changed it prints the `cdk diff` and asks *Deploy these infra changes? y/N*. Read the diff,
     then answer `y` (production always asks). Any change to `run.py` or the handler shows as new Lambda code;
     that is normal.
   - It ends with `Deployed.`. If it stops earlier, the push did not happen: fix what it said and run the
     command again.

7. **Look at https://slay-my-stats.com.** Hard-refresh (the stylesheets can be up to 5 minutes old). Check
   the page you changed, and that the browser console has no errors.

8. **Go back to gamma** for the next change: `git checkout gamma`.

To take a change back, `git revert <commit>` on `gamma`, then run these steps again. A deploy never touches
stored runs (`users/` and `raw/` in the data bucket), only the stack, the site files and the art.

#### Taking a release back without the owner

Use the agent role (`AWS_PROFILE=sms-claude`), from a release worktree, with the repo folder's `infra/.venv`
python. Use the release's own folder and the current tools. You don't need a worktree of the old commit.

- It works back to the first `main` commit with `INGEST_BUNDLE_FILES` (c916530, 2026-12-11). Older ones are refused.
- All the file, art, game-data and build checks run before anything live changes, so such a refusal leaves the
  stage as it was.
- Browser and intent checks don't run on a rollback.
- A newer parser never rebuilds stored runs on its own. When a release's parser version is higher than the one
  in the stage's rebuild marker, `release.py run`, `ship.py` and `deploy.py` stop before anything is pushed or
  switched. Undo, rollback, an unfinished rebuild and every other reason to rebuild need no flag. Pass one of these to `release.py run` (again with `--continue`), `tools/ship.py` or `tools/deploy.py`
  (`release.py undo` takes them too and adds them to the commands it prints):
  - `--patch-owed`: deploy the code, skip the rebuild and recount, and record `patch_owed` in that stage's
    marker. Writing the clean marker clears it: an allowed rebuild does, and so does `tools/patch_runs.py stamp
    --bucket` once the owed code is deployed (`undo` marks it owed again). Until then the same parser code
    ships without a flag, and a newer parser than the marker's other than the owed one stops.
    Shipping the old code again rebuilds every profile. It is refused when the stats layout or log reading
    changed too.
  - `--allow-rebuild "<reason>"`: rebuild. The reason is logged in `local_data/deploy-logs/rebuild-ok.log`.
  An unfinished rebuild keeps its own flag (below), and `--patch-owed` cannot
  skip it.
- A forward deploy (including one that ships a revert) marks the stage's rebuild marker unfinished before it
  switches anything, whenever the parser, known IDs, log reading or stats layout differ from the last finished
  rebuild, and writes the clean marker only after every pass succeeded. If it can't write the mark, it is
  refused. The next deploy of an unfinished stage (also one declined or failed before the rebuild) rebuilds
  what was owed: every profile for a parser or known-ID change, every stored log for a log reading change, the
  stats for a layout change (only the stats if the passes finished and the recount failed). The forced re-read can also change runs
  the failed release never touched (it takes what the current reader says); the log pass saves replaced files
  in `local_data/rebuild-backups`, the parser rebuild saves none. Numbers stay half new until that deploy
  finishes. Before rehearsing this on gamma, copy its profiles and marker and write down how to restore them.
- A forward deploy whose rebuild does not finish fails (non-zero, no deploy pass recorded), the first time too.
  While the marker says `unfinished rebuild`, `ship.py`'s plan says so and what would run, and `ship.py` and
  `deploy.py` refuse the stage. To accept the rebuild, pass `--allow-unfinished-rebuild` to
  `python tools/release.py run` (with `--continue <sha7>` for prod), `tools/ship.py` or `tools/deploy.py`. The
  flag is per command, and gamma and prod each have their own marker. `release.py undo` takes it too and adds
  it to the `ship.py` commands it prints. `ship.py` also refuses without it when the marker can't be read.
  The release that first brings the flag in must be run by its own runner, because an older one rejects the
  flag: build it with `python tools/release.py merge <branch>`, then from the release worktree it makes, run
  `python tools/release.py run --allow-unfinished-rebuild`. The same holds for `undo`: use the release
  worktree's `tools/release.py`. A rebuild that finishes writes the clean
  marker, which clears it. A `--rollback` needs no flag.
- If a profile keeps failing `--strict`, the ways out are a `--rollback`, or `tools/rebuild_profiles.py` with
  `--bucket`, `--steam-id` and `--allow-drop <start times>` (removes those published runs), then redeploy.
- Stored runs are not put back. A rollback restores code and never rebuilds profiles. Restoring stored runs is a
  separate step, from the backup or with a rebuild.
- The site-wide stats are recounted only when what the rebuild reads differs from the stage's last rebuild, or the
  branch tip has another parser or log reading version (a release that failed part way). A failed recount only
  warns. If the stage's rebuild marker can't be read or written, the rollback is refused
  before anything changes.

1. Pick the last good commit `<good>` (the previous prod tip, see `git log origin/main`).
2. Gamma first: `python tools/ship_live.py gamma --redeploy <good> --rollback` (no push). Check the deploy
   ends with `Smoke test passed` (the signed-in upload check is part of it). The upload check's test account is
   not held to the per-address cap of 5 uploads an hour, and neither is the deploy's smoke check when it signs in as
   that account. If the smoke test says `COULD NOT CHECK`, clear the cause and re-run it rather than skipping it.
3. Then prod: `python tools/ship_live.py prod --redeploy <good> --rollback --confirm-prod <good7>`
   (`<good7>` is the first 7 characters of `<good>`). Prod refuses unless gamma last passed that commit, so
   step 2 must come first.
4. Check: `python tools/whats_at.py live` shows `<good>` on prod, the Lambda `CodeSha256` changed
   (`aws lambda get-function-configuration`), the site pages return 200, a signed-out `/auth/upload` returns
   401, and the alarms are OK.
5. To go forward again, redeploy the branch tip the same way (gamma, then prod), without `--rollback`. Only a
   deploy of the tip re-reads the runs uploaded during the rollback, and it rebuilds every profile once. If the
   rollback crossed a `DERIVATION_VERSION` change, the next forward deploy (the tip or a revert) also re-reads
   every log, so compare the numbers before and after.

This was tested on gamma (b2ab140 to 07d5d38 and back); the same two-step order applies to prod.

### Rolling a change out by hand

From a change to gamma, with the commands to type. Production comes after, once you have looked at gamma.

1. Start from `gamma`, on a branch of its own:

   ```sh
   git checkout gamma && git pull
   git checkout -b my-change
   ```

2. Make the change, then check it locally:

   ```sh
   infra\.venv\Scripts\python.exe build_site.py                   # builds dist/
   infra\.venv\Scripts\python.exe -m unittest discover infra/tests # must end in OK
   infra\.venv\Scripts\python.exe tools/serve_site.py --port 8123 # http://127.0.0.1:8123/
   ```

   Start `serve_site.py` fresh each time; a long-running one can serve an older build.

3. Commit, merge into `gamma` and ship it. ship.py pushes, then deploys what git took:

   ```sh
   git commit -am "What changed and why"
   git checkout gamma
   git merge --no-ff my-change
   infra\.venv\Scripts\python.exe tools/ship.py gamma
   ```

   The hook stops the push if there are uncommitted changes to tracked files, or if `gamma` isn't what is
   checked out. If the stack changed it shows the `cdk diff` and asks y/N (any change to `run.py` or the
   handler counts, as new Lambda code). It ends with `Deployed.`

4. Look at https://gamma.slay-my-stats.com after signing in with an account in `gammaAllowedSteamIds`. `app.js` and `index.html` are
   invalidated by the deploy; the stylesheets can be up to 5 minutes old, so hard-refresh if a style looks
   wrong.

5. Production: follow [Publishing gamma to production](#publishing-gamma-to-production).

To deploy without pushing, run the same tool directly. It deploys the working tree as it is, committed or not:

```sh
infra\.venv\Scripts\python.exe tools/deploy.py --stage gamma    # gamma
infra\.venv\Scripts\python.exe tools/deploy.py                  # production
```

By hand (an undo, for one), run `tools/rebuild_profiles.py --all --strict` once. One run rebuilds every
profile and then refreshes the multiplayer links, and prints the seconds each profile and the links pass took.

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
