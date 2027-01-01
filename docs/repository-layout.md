# Repository layout

Part of the [README](../README.md) docs.

```text
slay-my-stats/
├── run.py                   Reads .run files into dashboard data. The upload Lambdas parse with it.
├── shop_prices_seed.py      What each shop asked for its relics, replayed from the run's seed (run.py uses it).
├── shop_balance.py          Whether what was left on a shop shelf could be afforded, from the whole visit's gold (run.py uses it).
├── relic_rolls.py           Checks the mod's log of multiplayer relic chests and their rock paper scissors rolls (run.py and the upload Lambdas)
├── build_site.py            Builds dist/ for the site: index.html, app.js, catalog.json
├── dashboard.css            Dashboard styles
├── js/                      Dashboard code, one module per page or concern (shared)
│   ├── data.js              window.DATA shape and helpers
│   ├── aggregation.js       filtering and stat roll-ups
│   ├── page-nav.js          tabs and the shared filter bar
│   ├── fight-tables.js      Overview page: per-boss and per-elite fight lanes
│   ├── run-detail.js        Runs page
│   ├── run-records.js       Runs page: Run records and win badges
│   ├── run-help.js          Runs page: the suggestions the mod made on a run, asked or not (card picks, shops, map moves and the bot-pick kinds; a small table of screens asked, not asked and not recorded with how many were followed; a shown call with a `src` is drawn as the suggested pick, whoever made it, with no bars)
│   ├── cards-page.js        Cards page (and the favorites tallies the Relics page shares)
│   ├── relics-page.js       Relics page
│   ├── events-page.js       Events page: each option taken at an event, how often, what it handed over;
│                             sectioned by act, with a search box and the event's own illustration
│   ├── partners.js          Partners page: the group and partner list and the team view (records, lineups, favorite cards)
│   ├── seeds.js             Seeds page
│   ├── charts.js            Chart.js setup
│   ├── chart-expand.js      the button on every graph's title row that opens it large (Esc, ×, or a click outside closes it)
│   ├── card-face.js         card rendering
│   ├── whatif.js            Run Detail's "What if": the other decks a run's recorded offers could have built
│   ├── render-helpers.js    shared markup builders, and fillTableProgressively (long tables build a chunk at a time)
│   ├── popup-place.js       placePopup: the one placement rule (side, clamp, sticky bars) for every floating box
│   ├── tooltip.js           floating tooltips (can be moused into; Esc or a tap outside closes them; hover events a tap leaves behind are ignored)
│   ├── item-tips.js         card faces, the shared enlarged-card hover (card pop) and relic tooltips (also on the site's front page)
│   └── update.js            re-render on filter change
├── vendor/chart.umd.js      Chart.js 4.4.0 (MIT), served from the site as /chart.js so a slow CDN can't blank the page
├── site/                    Site-only code
│   ├── boot.js              router: player finder + site stats on /, profiles on /u/<slug>, pages
│   ├── pages/               hand-written pages: <name>.html is served at /<name> (see its README)
│   ├── tips/tips.json       the Tips page's tips and each video's upload date and game build, plus optional per-tip status (checked on every build); drawn by tips.js
│   ├── whats-new/           What's new posts, one HTML file each, shown on pages/whats-new.html (see its README)
│   ├── home-intro.html      the home page's hero: title, upload button, preview picture
│   ├── home-preview.webp    that picture, and og-preview.png (the link preview): shots of a made-up player,
│   │                        retaken by hand when the dashboard's look changes
│   ├── fonts/               Kreon (headings), with its licence
│   ├── players.css          site bar, finder, site stats, pages
│   ├── speed.js             page speed reports (/perf.txt): time to show a page, slow taps, pop-ups that shut themselves, script errors
│   ├── upload.js            Steam sign-in and the upload panel
│   ├── upload.css
│   ├── feedback.js          feedback panel on every page (talks to /auth/feedback)
│   ├── tips.js              Tips page: filters, counts, address state (loaded on /tips only)
│   └── whats-new.js         What's new reactions and requests, and the site bar's new-post dot (talks to /auth/reactions)
├── intent-checks/           one spec per UI branch (what it is meant to change, as assertions); see its README
├── infra/                   CDK app
│   ├── app.py
│   ├── slay_my_stats/slay_my_stats_stack.py   every AWS resource (see "AWS resources")
│   ├── lambda/ingest/handler.py               the upload Lambdas (ingest, process, failure), the gamma Steam login and the feedback router
│   ├── lambda/ingest/measured.py              per-floor energy and card numbers, read from a run's event log at upload
│   ├── lambda/ingest/records.py               the run page's Run records (largest turn, hit, Block) and win badges, read at upload
│   ├── lambda/ingest/feedback.py              the gamma feedback inbox (session check, notes, replies, resolve)
│   ├── lambda/ingest/reactions.py             What's new reactions and who asked for a post, kept in the feedback table
│   ├── lambda/ingest/views.py                 page views, counted from CloudFront's access logs for the morning digest
│   ├── lambda/ingest/speed.py                 page speed reports (/perf.txt), read from the same logs for the morning digest
│   ├── lambda/ingest/digest_html.py           the morning digest as an HTML email (tables), sent through SES
│   ├── lambda/ingest/health.py                the morning digest's Health section: kill-switch budget (the burst alarm), quiet failures, mod log health, rebuilds, scheduled jobs
│   ├── lambda/ingest/mod_pack.py              the mod's daily stats snapshot
│   ├── lambda/ingest/snapshots.py             which snapshot the mod rated each uploaded run on, checked against the current one (reported for trends)
│   ├── tests/test_ingest.py, test_measured.py, test_log_health.py, test_feedback.py, test_gamma_auth.py, test_views.py, test_whats_new.py
│   └── requirements.txt     CDK, boto3
├── tools/
│   ├── serve_site.py        local dev server emulating CloudFront + the Lambda
│   ├── preview.py           build + restart the local preview and prove it serves the fresh build (worktree-safe)
│   ├── test_preview.py      preview.py's port ownership and hash proof, with fakes
│   ├── test_command_contract.py  `--help` of ship/preview/deploy has no side effect, from a clean checkout
│   ├── deploy.py            pre-push validation and the deploy ship.py runs (see "Deploying")
│   ├── ship.py              the one way to deploy: plan, pin, push, watch (see "Deploying")
│   ├── release.py           ready queue and one release per merge onto gamma; ship.py refuses anything else (see "Releases")
│   ├── work_status.py       what the release and test runs are doing right now, in words for a phone (`--watch`)
│   ├── intent_check.py      the intent-check runner: validates a spec, serves a worktree, asserts on the page (see "Releases")
│   ├── test_intent_check.py intent_check.py's spec rules, UI classification and runner, on a tiny local page
│   ├── whats_at.py          what origin/<branch> or the live site holds right now, from a fresh fetch or the served build.json
│   ├── s3_burst_report.py   what drove S3 request cost on a day: the data bucket's access logs, next to Cost Explorer with `--cost-explorer` (read-only, sampled; see "Health" in architecture.md)
│   ├── claude_push_guard.py Claude Code hook that blocks raw pushes to gamma/main and direct deploys
│   ├── install_shared_hooks.py installs the pushed-history guard and pull-main hook for every worktree (core.hooksPath)
│   ├── test_deploy_lock.py  the deploy lock and commit export, on a throwaway repo
│   ├── browser_checks/      Playwright scripts to run by hand against a local preview (test_whatif.py, test_roster.py, ...); pytest does not collect them
│   ├── check_month_stall.py browser check, by hand: a player page whose month downloads stall, reset or crawl
│   ├── check_speed_reports.py browser check, by hand: what a local preview asks /perf.txt for (site/speed.js)
│   ├── speed_section.py     the page speed section of the digest
│   ├── stall_server.mjs     the local HTTP/2 server that check puts in front of the preview
│   ├── check_run_link.py    browser check: repeat visits to a run link download only the months that changed
│   ├── smoke_site.py        loads the deployed site as a visitor would (on gamma, also one /auth/upload); deploy.py runs it last
│   ├── upload_check.py      gamma-only end-to-end check of the signed-in upload (minted test cookie, upload, replay, refusals)
│   ├── build_user_blob.py   local history -> local_data/, as an upload would
│   ├── rebuild.py           rebuild profiles and recount the stats in AWS (the normal way)
│   ├── rebuild_profiles.py  re-parse kept uploads into profiles (offline; after a parser fix)
│   ├── shared_dir_store.py  lets the processes of a local rebuild share one local_data/ folder
│   ├── build_event_catalog.py  event_catalog.json (event options, which acts each event belongs to, and its illustration)
│   ├── derive_shop_prices.py  shop_prices.json: the game's card shop price rule (base by rarity, colorless
│   │                          multiplier) and the shop-discount relics; checks the file against the source
│   ├── derive_relic_prices.py relic_prices.json: each relic's shop list price (run.py uses it to tell whether a
│   │                          shelf relic was affordable); checks the file against the source
│   ├── derive_card_shop.py  card_shop.json: the cards a shop sells, with rarity and type now and in earlier
│   │                          versions (run.py splits a shop visit by it); --write regenerates it
│   ├── build_mod_pack.py    builds the mod's snapshot locally, or publishes gamma's
│   ├── rebuild_stats.py     recount users/_stats.json.gz and each player's _seeds.json.gz
│   ├── relic_rolls_replay.py  the multiplayer relic rolls replayed from a run's seed, counted by check_published.py
│   ├── check_ending_fight.py page, fight_demand.py and run_db.py ratings held together over downloaded runs
│   ├── check_rating_cuts.py page, fight_demand.py and run_db.py act and run ratings held together, and what differs from a revision
│   ├── compare_data.py      what differs between two copies of the data store (see "Comparing two copies of the data")
│   ├── compare_runs.py      every stored run record in a copy of the data against this code's rebuild of it (read-only)
│   ├── patch_runs.py        change listed stored run records in a data copy without a rebuild (plan, apply, verify, stamp, undo)
│   ├── check_published.py   published numbers against the run files and event logs (see "Checking published numbers")
│   ├── number_checks/       more rules for check_published.py (base.py: what a rule is; registry.py: the list and --changed), and registry.json: which rule covers each published number
│   ├── build_measured_cards.py  card costs and junk per game build for the ingest Lambda, cut from game_builds/ at bundle time
│   ├── build_known_ids.py   the game's characters, cards and relics for the ingest Lambda, cut at bundle time
│   ├── retired_ids.json     content the game has since removed, still in older runs
│   ├── extract_game_ids.py  every content ID in the game source, into the ignored game_ids.json
│   ├── build_run_ids.py     the second table of real content (run_ids.json), cut at bundle time
│   ├── unsettled_ids.json   IDs seen in runs, not shown to be a mod's, that count as real
│   ├── modded_ids_dry_run.py what the off-game content check would catch in a local site copy
│   ├── find_unknown_ids.py  lists what held runs name, from raw/
│   ├── remove_profile.py    take a profile off the site
│   ├── remove_runs.py       take single runs (by ts) off a profile
│   ├── refresh_game_data.py game-data pipeline driver (see "Refreshing game data")
│   ├── export_game_data.py  drives the game to export its data and render every card face
│   ├── import_game_data.py  folds that export into the site's data files
│   ├── extract_card_data.py, downscale_*.py, bake_*.py   its steps
│   ├── diff_game_data.py    what changed in the cards, relics and potions between two game versions
│   ├── game_builds.py       per-build game data: snapshots (art by content hash + catalog), the index, the guard
│   ├── game_builds_policy.json  owner-approved build -> build mappings and the beta builds
│   ├── data_only_snapshot.py  writes one data-only snapshot through game_builds.snapshot_data_only (the step `auto_snapshot.py` runs)
│   ├── build_watch.py       hourly: spots a new game build, archives its files, compiles the mod, takes the data-only snapshot itself via `auto_snapshot.py` and queues the card_versions data branch via `auto_queue.py`, local only (`--prod` is a manual scan of held BUILD.* runs on prod) (see docs/game-patch-update.md); install_build_watch.ps1 registers the task
│   ├── daily_tests.py       every test on the latest origin/main once a day, silent unless it fails; install_daily_tests.ps1 registers the task
│   ├── number_check.py      rebuilds a copy of gamma's data with this code and checks it, before a number release ships
│   ├── release_data_check.py the published-number rules on gamma's data during a release; release_data_check_accepted.json beside it
│   ├── daily_data_check.py  the live data against the raw uploads once a day; answer_key.json and daily_data_check_accepted.json beside it, install_daily_data_check.ps1 registers the task
│   ├── extract_power_data.py  power_data.json, from the game DLL
│   ├── derive_encounter_slots.py  encounter_slots.json: which monster stands in each encounter slot, from the game code
│   ├── synergy_precision.py   trims the broad card-text synergy matches to the ones a deck's play justifies
│   ├── check_styles.py      fails on a font size off the type scale (run by the pre-commit hook)
│   ├── power_curve/         offline deck-strength tools: the sim, the formula and its fit (see its README)
│   └── requirements.txt     pipeline requirements
├── githooks/pre-push        validates a push of main or gamma (tools/deploy.py --pre-push); only ship.py gets past it.
│                            Every push first runs tools/check_pushed_history.py (see below)
├── docs/                    architecture diagram source (draw.io)
└── images/                  README screenshots and the architecture diagram
```

Generated and ignored: `dist/` (site build), `local_data/` (dev server data), `infra/cdk.out/`, and the
full-resolution `pck_recover*/` game extractions.

**Not in the repo:** the game's art and data. They're Mega Crit's, so they aren't redistributed here;
[Refreshing game data](game-data.md#refreshing-game-data) builds them from your own copy of the game into these ignored
paths:

```text
├── card_data.json           card metadata, as the game reports it
├── relic_data.json          relic metadata
├── potion_data.json         potion metadata
├── card_variants.json       what a card's saved per-instance state makes it (e.g. Mad Science's roll)
├── enchantments_data.json   enchantment titles and per-amount text
├── mod_advice.json          the mod's card-suggestion data, published by mod_pack.py as `mod/v1/advice.<hash>.json` (checked by infra/tests/test_mod_pack.py)
├── power_data.json          what each power does, for the offline deck-strength formula (also feeds the run page's "Synergies" via build_site.py's build_synergy)
├── encounter_slots.json     the game's slot ids per encounter ("first", "segment2") and monster names, so run records name the enemy; committed
├── deck_strength.json       every card's and relic's numbers, for the offline tools; the site doesn't read it
├── fight_demand.json        each encounter's HP and what winning runs did on it (averages, and the best tenth), per ascension tier, and the quarters of winning acts, for the Runs page's Keeping Up section
├── measured_runs.json       what the owner's local logs did, for the same charts (uploaded runs carry theirs as `measured`)
├── data_provenance.json     which game build produced the data and art
├── card_final/              finished card images, base and upgraded, 332x454 (served)
├── card_portraits/          card art thumbnails (served)
├── enchantment_images/      enchantment icons (served)
├── thumbs/                  icon-size copies of the art, and thumbs/lg/ for the Cards table's faces (served)
├── relic_images/            (served)
├── potion_images/           (served)
├── node_icons/              map node icons (served)
├── event_images/            event illustrations, shown beside each event on the Events page (served)
├── ui_icons/                energy icons, character portraits, map_scroll.webp, the art of every page's header band (served)
├── encounter_art/           one picture of each fight's monsters, for the fight tooltips (served, committed)
└── card_chrome/             card frames and banners (input to the superseded bake_finished_cards.py; not served)
```
