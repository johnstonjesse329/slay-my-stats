# slay-my-stats

Yet another Slay the Spire 2 analysis solution, but this time it's focused on you and your progression, not
social stats. You can [upload your run history by hand](https://slay-my-stats.com/upload)
or install the [Slay My Stats mod](https://github.com/johnstonjesse329/slay-my-stats-mod#install)
for automatic uploads, more detailed fight logs, and in-game stats.
Your profile lives at `/u/<name>`, named after your Steam name, and anyone can
find it on the Players page.

**Overview:** totals, the ascension tracker (each character's highest win, the game's Dread gem past A10; its header counts the characters with an A10 win and a Dread win, solo and multiplayer, and the longest A10 and Dread win streaks), then a table of each character's win rates and records. Below the win charts, "Wins and drafting help" shows, for each character with a run from a mod version that offers suggestions, three plots over its run number from its first to its last such run: the suggestions asked for in each run (a dot per run, 0 when none was asked; runs without the mod are left out; one shared scale across characters) with a line of the average over its last 10 such runs from the tenth on, the win % of the last 20 runs, and a step line of the highest ascension won so far (A0 to A10; a character with a Dread win has the line step up to a level well above A10 that is labelled with the Dread gem; all of its history, before any filter; hover or tap a rise for the run it was first won on). Each character's three plots open large together with the button beside its name.

![Overview tab of a player profile](images/site-overview.png)

**Runs:** every run in a list, with its character, ascension, the party's character heads (one head when solo, and on a phone the word Solo or Multi, since four heads don't fit there), result, floor, reading and date; pick one to see its path, fights, its deck and relics floor by floor, and
its final deck, including any enchantment a card is carrying. The run's floor charts all share the
same floors, and dragging across any of them picks a span: a panel under that chart adds up what
changed in it — cards in, out and upgraded, relics gained and lost, the fights and damage, and where
the HP ended up — so a stretch that went wrong can be read as a whole instead of floor by floor. Esc
or a click clears it. Each deck is tagged with what it's built
around (Exhaust, Poison, Souls...) and the list filters on those tags. The final deck's **Explore
synergies** section groups its connections by archetype (Strength, Exhaust, Orbs, Osty, Shots...), each
group showing what feeds a payoff and what it pays off and the reason they connect. Cards open on tap;
relics show their art and rules text in place, since there is room beside the cards. Each run has its own
link (`/u/<name>#detail/<run timestamp>`, the address
bar or **Copy link** in the run's header), and opening one shows that run whatever filters you had saved.
A multiplayer run that the other players uploaded too names them on its **Party** line. Each name is a tab that
shows that player's copy of the run in place, with a link to it on their profile. Player buttons stay in view
while scrolling the floor charts. **Everyone** compares HP, damage and gold on shared charts. Each seat gets
a solid line in its own color, even when players chose the same character. Selecting an individual player
keeps their color on the HP, gold and damage charts. Per-turn damage charts show
historical win ranges. Desktop tooltips compare the party's fight values together and list card and relic changes
by player underneath. Deck composition, deck rarity and relic rarity get a
detailed panel per player. On phones, the **Breakdown** picker switches these panels together. Dragging across
a chart lists each player's card and relic changes over those floors.
Multiplayer damage done uses enemy HP loss from mod events that identify the attacking seat, averaged
over the fight's turns. A compatible log can supply any seats it recorded, and charts flag missing
coverage. Standard run files still supply damage taken for each available player's copy.
**Played with** above the list narrows it to the runs with the
players you pick (see [Co-op links](#co-op-links)). A seed you played more than once numbers its attempts: a "#2" by
the character in the list, the start time in place of the date for attempts on the same day, and "Attempt 2 of 3" in
the run's header with links to the others.

![Runs tab showing a run's rating and Keeping Up by Floor](images/site-run-detail.png)

**Cards:** each character's most-picked, best win rate and most-bought card of each rarity, yours beside every player's, then pick and win rates for every card.

**Relics:** the same for relics.

**Partners:** `/u/<name>#partners` lists the groups you play in (2 or 3 other players seen together) and each single partner, by runs together with their wins and losses. A tile opens the team view (`#partners/<a>+<b>+<c>`, 1 to 3 other players; a single `#partners/<name>` link still works): the runs together, one column per player in a table of records (Hype and OP runs, biggest damage and block turn, most damage and block given to teammates in a turn, most debuffs and cards given in a fight, relics, elites, deck size, copies of one card, flawless boss kills) each linking to that player's run, a lineups table (characters per player, wins and losses), and each player's favorite multiplayer cards and synergies. A toggle limits it to games with exactly this group. A run counts only when every player's copy exists and their own links point back; a record says when it was recorded in fewer runs than the team played. `js/partners.js`; the matching and record math are tested by `tools/test_partners.py`.
![Cards tab with card pick rates](images/site-card-stats.png)

The dashboard has five pages: Overview, Runs, Cards, Relics and Seeds. They cover win
rates by character, ascension and build, boss and elite results, card and relic picks, per-floor HP and damage,
and seed lookup, among your own runs or everyone's.

**What's new** (`/whats-new`) lists what's shipped on the site and the mod, newest first. Open older posts
by clicking their headings. Each post has its own
link (`/whats-new/<id>`). Anyone can read it. Signed in through Steam, you can react to a post with one
of six of the game's icons (Rest Site, Elite, Red Skull, Glass Eye, Unknown, Happy Flower), and a post that closes
feedback notes says how many players asked for it, with "You asked for this" for those who did. The site bar marks
What's new with a dot until that browser has opened it since the newest post. On narrow screens the dot shows on the bar's More menu, which holds About, Feedback and What's new; Players, OP runs and Upload runs stay on the bar. Posts are files in `site/whats-new/`
(see [its README](site/whats-new/README.md)).

The filter bar is sticky on every page. Overview uses the same bar with only Modes, Build and Date
unlocked, so Daily and Blitz can be viewed apart from Standard and Dread; the other filters are greyed out
at their defaults and apply on the other pages. Overview keeps its own modes, builds and dates, and the
filters set on Runs, Cards, Relics and Seeds are restored when you leave it. Runs and Seeds open on every game mode, so a player who mostly plays Daily or Custom sees their own runs; Cards, Relics and Events open on Standard and Dread, the modes their all-players columns count, and each of the two groups keeps its own Modes ticks (`runModes` and `modes` in a saved filter). A run that isn't Standard carries its mode's tag (Daily, Blitz, Dread, Custom) in the run header. The summary line shows the
matching run count and selections, and selections that differ from the built-in defaults highlight the bar.
Reset filters also clears the saved default in
that browser. Saving All builds includes future patches; a saved build selection with
no builds in common with another profile falls back to all of that profile's builds.
The filter bar's Filter set dropdown pins Default above saved presets.
It selects a matching preset as controls change, otherwise prompting to choose a preset.
Named presets are stored in this browser; Save as default remembers the current
selection for future visits. Copy filter link includes the selections and takes precedence
over the recipient's saved default; opening a link does not overwrite that default.

**Contents:** [Repository layout](#repository-layout) ·
[How it fits together](#how-it-fits-together) ·
[The website](#the-website) ·
[Development](#development) ·
[Refreshing game data](#refreshing-game-data)

## Repository layout

```text
slay-my-stats/
├── run.py                   Reads .run files into dashboard data. The upload Lambdas parse with it.
├── build_site.py            Builds dist/ for the site: index.html, app.js, catalog.json
├── dashboard.css            Dashboard styles
├── js/                      Dashboard code, one module per page or concern (shared)
│   ├── data.js              window.DATA shape and helpers
│   ├── aggregation.js       filtering and stat roll-ups
│   ├── page-nav.js          tabs and the shared filter bar
│   ├── fight-tables.js      Overview page: per-boss and per-elite fight lanes
│   ├── run-detail.js        Runs page
│   ├── run-records.js       Runs page: Run records and win badges
│   ├── run-help.js          Runs page: the suggestions the mod made on a run, asked or not (card picks, shops, map moves and the bot-pick kinds; one total in the header, asked and not asked split; a shown call with a `src` is drawn as the suggested pick, whoever made it, with no bars)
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
│   ├── tooltip.js           floating tooltips (can be moused into; Esc or a tap outside closes them)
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
│   ├── upload.js            Steam sign-in and the upload panel
│   ├── upload.css
│   ├── feedback.js          feedback panel on every page (talks to /auth/feedback)
│   ├── tips.js              Tips page: filters, counts, address state (loaded on /tips only)
│   └── whats-new.js         What's new reactions and requests, and the site bar's new-post dot (talks to /auth/reactions)
├── infra/                   CDK app
│   ├── app.py
│   ├── slay_my_stats/slay_my_stats_stack.py   every AWS resource (see "AWS resources")
│   ├── lambda/ingest/handler.py               the upload Lambdas (ingest, process, failure), the gamma Steam login and the feedback router
│   ├── lambda/ingest/measured.py              per-floor energy and card numbers, read from a run's event log at upload
│   ├── lambda/ingest/records.py               the run page's Run records (largest turn, hit, Block) and win badges, read at upload
│   ├── lambda/ingest/feedback.py              the gamma feedback inbox (session check, notes, replies, resolve)
│   ├── lambda/ingest/reactions.py             What's new reactions and who asked for a post, kept in the feedback table
│   ├── lambda/ingest/views.py                 page views, counted from CloudFront's access logs for the morning digest
│   ├── lambda/ingest/digest_html.py           the morning digest as an HTML email (tables), sent through SES
│   ├── lambda/ingest/mod_pack.py              the mod's daily stats snapshot
│   ├── lambda/ingest/snapshots.py             which snapshot the mod rated each uploaded run on, checked against the current one (reported for trends)
│   ├── tests/test_ingest.py, test_measured.py, test_feedback.py, test_gamma_auth.py, test_views.py, test_whats_new.py
│   └── requirements.txt     CDK, boto3
├── tools/
│   ├── serve_site.py        local dev server emulating CloudFront + the Lambda
│   ├── preview.py           build + restart the local preview and prove it serves the fresh build (worktree-safe)
│   ├── test_preview.py      preview.py's port ownership and hash proof, with fakes
│   ├── test_command_contract.py  `--help` of ship/preview/deploy has no side effect, from a clean checkout
│   ├── deploy.py            pre-push validation and the deploy ship.py runs (see "Deploying")
│   ├── ship.py              the one way to deploy: plan, pin, push, watch (see "Deploying")
│   ├── release.py           ready queue and one candidate per release; ship.py refuses anything else (see "Release train")
│   ├── whats_at.py          what origin/<branch> or the live site holds right now, from a fresh fetch or the served build.json
│   ├── claude_push_guard.py Claude Code hook that blocks raw pushes to gamma/main and direct deploys
│   ├── install_shared_hooks.py installs the pushed-history guard and pull-main hook for every worktree (core.hooksPath)
│   ├── test_deploy.py       the deploy lock and commit export, on a throwaway repo
│   ├── test_whatif.py       Run Detail's "What if" panel, desktop and the iPhone 16 presets
│   ├── smoke_site.py        loads the deployed site as a visitor would; deploy.py runs it last
│   ├── build_user_blob.py   local history -> local_data/, as an upload would
│   ├── rebuild.py           rebuild profiles and recount the stats in AWS (the normal way)
│   ├── rebuild_profiles.py  re-parse kept uploads into profiles (offline; after a parser fix)
│   ├── build_event_catalog.py  event_catalog.json (event options, which acts each event belongs to, and its illustration)
│   ├── derive_shop_prices.py  shop_prices.json: what a card costs in a shop, from the visits that bought
│   │                          exactly one (a run's gold before the visit minus the gold after); also the
│   │                          shop-discount relics and their percentages
│   ├── build_mod_pack.py    builds the mod's snapshot locally, or publishes gamma's
│   ├── rebuild_stats.py     recount users/_stats.json.gz and each player's _seeds.json.gz
│   ├── build_measured_cards.py  card costs and junk per game build for the ingest Lambda, cut from game_builds/ at bundle time
│   ├── build_known_ids.py   the game's characters, cards and relics for the ingest Lambda, cut at bundle time
│   ├── retired_ids.json     content the game has since removed, still in older runs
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
│   ├── build_watch.py       hourly: spots a new game build, archives its files, compiles the mod, local only (`--prod` is a manual scan of held BUILD.* runs on prod) (see docs/game-patch-update.md); install_build_watch.ps1 registers the task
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
[Refreshing game data](#refreshing-game-data) builds them from your own copy of the game into these ignored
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

## How it fits together

```mermaid
flowchart TB
    game["Slay the Spire 2"] -- "saves after every run" --> runs[("history/*.run")]

    subgraph online["Online"]
        direction LR
        upload["Browser<br/>(Steam sign-in)"] --> lambda["Ingest Lambda<br/>(runs run.py)"]
        lambda --> s3[("S3<br/>player profiles")]
        s3 --> cf["CloudFront<br/>slay-my-stats.com<br/>/u/#lt;name#gt;"]
    end

    runs --> online
```

**The site is static.** Every page is the same `index.html` and `app.js`, stored in S3 and served by CloudFront
from its edge locations worldwide. No server builds pages: visiting `/u/<name>` loads that player's runs (a small summary,
`users/<slug>.json.gz`, then a file per month of runs), and the dashboard code computes every stat in the browser.

**Uploads appear on the next page load.** The browser sends new runs straight to S3, and a Lambda parses them with
`run.py` and writes them into the player's month files; there's no build step. The profile summary is never cached by
CloudFront, and the browser checks for a newer copy on every visit, so a new upload shows up right away. If nothing changed, that check returns a few
hundred bytes. Month files are fetched at a URL that carries the month's run count and newest run (`?v=`), so the
browser keeps them for a year and only a month that changed is downloaded again. The built files (`app`, `catalog`, `boot`,
the CSS and the other scripts) carry a hash of their content in the name (`app.5d4c14bd6b.js`) and are cached for a year too;
`index.html`, which names them, is checked on every visit, so a deploy reaches everyone at once.

**The home page** reads two small files the Lambda also updates on each upload: the player list for its recent uploads, and
the site-wide running totals (see [Site-wide stats](#site-wide-stats)).

**Server-side code** is just the upload Lambdas (one checks the Steam sign-in and hands out an upload URL, one
adds each upload to its profile), the budget kill switch, and a morning email of the day's uploads. Viewing a page runs no Lambda,
apart from the What's new page asking the ingest Lambda for its reaction counts and who reacted; the only other code involved is a small
CloudFront Function that sends every `/u/<name>` address to `index.html`.

## The website

The site is static: an S3 bucket behind CloudFront. The only server-side code is the Lambdas that handle
uploads. For each player they store gzip'd JSON, a summary with their Steam name and their parsed runs a month per
file, which the browser downloads and renders. There are no accounts, sessions, cookies or database.

### Architecture

![AWS architecture: Route 53 and CloudFront in front of two S3 buckets; an ingest Lambda that verifies the Steam sign-in and hands out upload URLs; a process Lambda that merges uploads, with a failure Lambda behind it; a budget kill switch; and a daily digest Lambda](images/aws-architecture.png)

The diagram's source is [docs/slay-my-stats-architecture.drawio](docs/slay-my-stats-architecture.drawio); open it in
[draw.io](https://app.diagrams.net/) to edit, then re-export the PNG.
`python tools/check_docs.py` fails if the stack builds something the diagram doesn't show (or the reverse); the
pre-commit hook runs it when infra, docs or the README change.

### AWS resources

Everything is one CDK stack per stage, `SlayMyStatsStack` (`infra/slay_my_stats/slay_my_stats_stack.py`),
deployed to the CLI's default account and region (us-west-2 today), plus the feedback table in a stack of its
own, `SlayMyStatsFeedbackStack` (`infra/slay_my_stats/feedback_stack.py`), which only
`tools/deploy.py --feedback-table` deploys.

| Resource | Configuration | Why |
|----------|---------------|-----|
| **Site bucket** `slay-my-stats-site` | Private (CloudFront OAC only). Destroyed with the stack. | The built `dist/` plus game art. Rebuildable from the repo at any time. |
| **Data bucket** `slay-my-stats-data` | Private (CloudFront OAC for `users/*` and `mod/*` only). **Retained** if the stack is deleted (gamma too, and gamma's is versioned; old versions outside `feedback/` expire after 30 days). CORS for `https://slay-my-stats.com` POSTs, since uploads go straight here. Upload results expire after 7 days. | Players' uploads live only here. Standing the stack up again needs the old bucket imported, or emptied and deleted by hand, first. |
| **CloudFront distribution** | `slay-my-stats.com`, HTTP redirects to HTTPS, default root `index.html`. Behaviors below; `auth/*` goes to the ingest Lambda's Function URL. | One domain for the site, the profile data and the sign-in, so the browser needs no CORS and the session cookie stays on the site. |
| **CloudFront Function** (`ProfileUrlRewriteFunction`) | Viewer request, JS 2.0. Sets the URI to `/index.html`. | Page URLs like `/u/<slug>` have no S3 object. Rewriting at the edge keeps the shareable URL in the address bar. Attached only to page behaviors, so asset requests never pay for it. |
| **Route 53 A record** | Alias to the distribution, in an existing hosted zone. | The domain. The hosted zone is created outside CDK. |
| **ACM certificate** | Imported by ARN, us-east-1. | CloudFront only reads certificates from us-east-1. Created outside CDK. |
| **Ingest Lambda** | Python 3.12, 256 MB, 15 s timeout, one-week log retention. Function URL with no CORS, reached through CloudFront's `auth/*`. | The Steam sign-in and its 30-day session cookie, feedback, What's new reactions, and the upload URL: it checks the session and the rate limits, then hands out a presigned POST for one upload. No API Gateway, and it never sees the upload, so it stays small. |
| **Mod Lambda** | Python 3.12, 256 MB, 15 s timeout, one-week log retention. Same code as the ingest Lambda, answering only `/mod` and `/mod/runs`. Public Function URL, no CORS. | The game mod's door (see "Mod uploads"). Its own function so it can be shut off alone. |
| **Process Lambda** | Python 3.12, 1024 MB, 5 min timeout, one-week log retention. Invoked by S3 for each new `raw/` object, retried twice. | Parses an upload and merges it into the profile a month at a time, so it costs the same however big the profile is. A 20,000-run upload took ~50 s locally; only one that big runs long. |
| **Failure Lambda** | Python 3.12, 128 MB, 15 s timeout, one-month log retention. The process Lambda's on-failure destination; can only write `users/_uploads/*` and publish to the alert SNS topic, which has one email subscription. | When an upload has failed every retry, writes a failed result so the uploader's page says so instead of waiting, logs it, and emails you the raw key and the error. Lambda calls it directly, with no queue to poll, so it costs nothing unless something fails (SNS's first 1,000 emails a month are free). |
| **Digest Lambda** + schedule | Python 3.12, 256 MB, 60 s timeout, one-month log retention. Production only. An EventBridge Scheduler cron at 8 AM America/Chicago invokes it; it can read `users/*` and `analytics/*`, write `analytics/views/*`, read the access-log bucket's `site/*`, send email through SES, publish to the alert SNS topic, write the adoption table and put metrics in the `slay-my-stats` namespace. | A daily summary of uploads, feedback and page views, reported for trends (see [Page views](#page-views)). |
| **SES identities** | Production only. The domain, verified by DKIM records CDK adds to the hosted zone, and the alert email, verified once by a link SES sends to it (the account is in the SES sandbox, which can only send to verified addresses). | The digest goes out as HTML tables with a plain-text copy beside it. If SES refuses, the plain text goes through the alert SNS topic instead. A daily email stays well inside SES's free sends. |
| **Adoption table** `slay-my-stats-adoption` | DynamoDB, provisioned at 1 read and 1 write (inside the always-free 25), deletion protection, **retained**. Production only. One row a day, keyed by date. | The day's player, run and feedback counts, kept for trends. The digest also sends six of them, plus the day's page views and visitors, as CloudWatch metrics for the dashboard; CloudWatch keeps those 15 months, the table keeps them for good. |
| **Feedback table** `slay-my-stats-feedback` | DynamoDB, on-demand, point-in-time recovery, deletion protection, **retained**. Partition key `env` (`gamma`, `prod`), four indexes for the inbox's filters, TTL on the hourly throttle counters only. Its own stack, shared by both stages; IAM holds each Lambda to the `env` values it may read or write. | The feedback notes, their +1s, replies (`reply#`) and who follows each note (`follow#`), the FB-n counter, and the reactions on What's new posts (`react#`/`rcount#` items beside the notes, which every note query skips). One table so a note keeps its number and history wherever it is read from. |
| **SSM parameter** `/slay-my-stats/session-key` | SecureString, imported by name, production only; the ingest Lambda gets read and `kms:Decrypt`. | Signs the session cookie. Kept out of the template and the Lambda's settings, since anyone holding it could sign in as anyone. Rotating it signs everyone out. |
| **SSM parameter** `/slay-my-stats/steam-api-key` | SecureString, imported by name; the process and mod Lambdas get read and `kms:Decrypt`. | Steam Web API key for display names, and for confirming a mod's Steam ticket. CloudFormation can't create a SecureString with a real value, so it's created with the AWS CLI. |
| **Metric filters + alarms** `ModRequests`, `ModRefusals` | Production only. Counted from the mod Lambda's log lines marked `"via": "mod"`. Alarm at 30 requests in 5 minutes, or 10 refusals in 15; both notify the alert SNS topic. | A mod stuck sending in a loop, or someone poking at the mod path, emails you. A handful of requests a day is normal. |
| **Alarms** `LambdaErrors`, `LambdaThrottles`, `FeedbackWriteThrottles`, `FeedbackReadThrottles`, `DataBucketSize` | Production only. Lambda's region-wide Errors and Throttles (every function, gamma's too) and the feedback table's read and write throttles, 1 or more in 5 minutes; the data bucket past 1 GB, checked daily. All notify the alert SNS topic. One metric per alarm, since CloudWatch bills metric-math alarms per metric: with the two above and the two edge alarms, nine of the 10 free. | Any function failing (sign-in, uploads, feedback, processing, the digest, the kill switch), the site being throttled, feedback not saving, or the bucket filling up emails you. |
| **Dashboard** `slay-my-stats` | Production only, last two weeks by default. | Every alarm's state in both regions; players, total players, runs added and feedback filed per day (from the digest); Lambda invocations; DynamoDB capacity used by both tables; the data bucket's size and object count. |
| **Edge alarms** (`SlayMyStatsEdgeAlarmsStack`) | Its own stack in us-east-1, where CloudFront's metrics are; production's distribution only. An alarm on any 5xx in 5 minutes, and one on 20,000 requests in an hour; both notify that stack's own SNS topic, with the same email subscription. Deployed by hand: `infra\.venv\Scripts\python.exe tools/deploy.py --edge-alarms`. | The site erroring, or traffic far past anything seen so far, emails you. No 4xx alarm: a signed-out visit's `/auth/me` is a 401. |
| **Budget** `slay-my-stats-kill-switch` | A small monthly limit on actual cost, filtered to Lambda, CloudWatch and S3. Notifies SNS. | All of these stay inside the free tier at normal traffic, so spend past the limit means abuse. Route 53's fixed zone fee is left out so it can't trip it. |
| **SNS topic + kill-switch Lambda** | Python 3.12, 128 MB. Only permission: `lambda:PutFunctionConcurrency` on the ingest, mod and process functions. | Sets their reserved concurrency to 0. Budgets evaluate a few times a day, so this bounds a sustained attack rather than stopping it instantly. Undo by putting each function's cap back (`aws lambda put-function-concurrency --function-name <fn> --reserved-concurrent-executions <cap>`), not with `delete-function-concurrency`, which would drop the cost cap too. A later deploy only resets it if the cap in the template changes. Standing caps: process 10, mod 20, ingest 20, rebuild worker 60, rebuild coordinator 1. |

When `LambdaErrors` fires, `infra\.venv\Scripts\python.exe tools/lambda_errors.py --at <alarm time, UTC>` names the failing function and the first error per request (read-only; run it with the `sms-claude` profile).

Stack outputs: `SiteBucketName`, `DataBucketName`, `DistributionDomainName`, `IngestFunctionUrl` (which
`tools/deploy.py` reads when building the site) and `ModIngestFunctionUrl` (which the mod's install and Workshop
scripts read).

### Routing

| Path | CloudFront behavior | Origin | Caching |
|------|---------------------|--------|---------|
| `/u/*` | rewrite to `/index.html` | site bucket | optimized (`/index.html`'s cache entry) |
| `/<page>`, `/<page>/` (one pair per `site/pages/` file) | rewrite to `/index.html` | site bucket | optimized |
| `/feedback` (the feedback board, one of the pairs above) | rewrite to `/index.html` | site bucket | optimized |
| `/whats-new/*` (a What's new post's own link) | rewrite to `/index.html` | site bucket | optimized |
| `/users/*` | none | data bucket | **disabled**, so a profile shows an upload straight away |
| `/mod/*` | none | data bucket | optimized, for as long as each file's `Cache-Control` says |
| everything else (`/`, `/app.<hash>.js`, `/catalog.<hash>.json`, art) | none | site bucket | optimized |

`ids/*` in the data bucket has no behavior, so it's unreachable from outside.

That is production. Gamma caches nothing at the edge: every behavior is **disabled**, so a deploy shows there
at once with no invalidation.

Inside the page, `site/boot.js` decides what to draw from `location.pathname`: the player finder and
site-wide stats on `/`, a hand-written page on `/<page>` (fetched from `/page-<page>.html`; on `/whats-new/<id>`,
What's new scrolled to that post), or a
profile on `/u/<slug>`, which it loads by fetching the catalog (`/catalog.<hash>.json`), the profile summary
`/users/<slug>.json.gz` and then all its month files at once, joining them into `window.DATA` and then loading
`/app.<hash>.js`.

### Stored data

| Key | Served | Contents |
|-----|--------|----------|
| `users/<slug>.json.gz` | yes | profile summary: `{"v":2, "name", "parser", "months": {"YYYY-MM": [start times]}, "noRaw"}` |
| `users/<slug>/<YYYY-MM>.json.gz` | yes | that month's parsed runs: `{"v":2, "runs"}` |
| `users/<slug>/_seeds.json.gz` | yes | each run's seed, result and the cards and relics it offered, compact, for the Seeds page's All players toggle |
| `users/_index.json.gz` | yes | every player's slug, name, run count and last upload, plus the totals the Players page shows (wins, A10 wins, Dread wins, newest run, best ascension and Dread win per character), for the home page's recent uploads and the Players page |
| `users/_stats.json.gz` | yes | site-wide running totals for the home page (see below) |
| `users/_stats_acts.json.gz` | yes | the card and relic pick tallies split by act, kept apart so the home page does not fetch them |
| `users/_uploads/<id>.json.gz` | yes | one upload's result (counts, or why it failed), which the page that sent it polls. The id is random; expires after 7 days. |
| `users/<slug>/_coop.json.gz` | yes | the profile's co-op runs that other profiles have a copy of: `{"v":1, "runs": {"<ts>": {"i", "with": [{"slug", "ts", "i"}]}}}`, `i` being the party slot (see [Co-op links](#co-op-links)) |
| `mod/v1/pack.json.gz` | yes, at `/mod/` | the mod's daily stats snapshot: fight lines, card and relic win and pick totals and event choice totals; kept an hour |
| `cache/pick-models/<built>.json.gz` | no | a private copy of each published pick model, so a suggestion the mod recorded (with that `built`) can be re-scored with the exact model |
| `mod/v1/pack.meta.json.gz` | yes, at `/mod/` | `{"built", "id"}` of the snapshot above (both already in it), so the ingest can check an uploaded run's snapshot without downloading the pack |
| `analytics/snapshots/<upload id>.json.gz` | no | per mod upload, which snapshot its runs were rated on; reported for trends |
| `mod/v1/synergy.<hash>.json` | yes, at `/mod/` | the synergy tables the snapshot names; named by content, kept a year |
| `mod/v1/advice.<hash>.json` | yes, at `/mod/` | the mod's card-suggestion data the snapshot names (`mod_advice.json` at the repo root); named by content, kept a year, never deleted |
| `mod/v1/picks.json.gz` | yes, at `/mod/` | the mod's pick model: decision trees trained daily on winning OP, Hype and Mid runs' card rewards; kept an hour |
| `cache/pick-screens.json.gz` | no | those runs' reward screens (deck, offer, what was taken), handed from the benchmark to the pick model Lambda |
| `ids/<steamid>.json.gz` | no | `{"slug"}`, so an upload finds its profile |
| `coop/<seed>.json.gz` | no | every uploaded copy of a co-op game on that seed whose uploader shared the party's Steam IDs: `{"slug", "ts", "party", "i", "ids"}` |
| `raw/<steamid>/<time>-<id>.ndjson.gz` | no | every upload exactly as sent, so profiles can be rebuilt after a parser fix |
| `limits/` | no | when upload URLs were last handed out, per Steam account and per IP address |
| `analytics/views/<day>.json.gz` | no | one day's page views (see [Page views](#page-views)): views by page, player-page tab, player and run, visitors, and page loads by source. Counts only. |

A profile is split by month so an upload only reads and writes the months it adds to, and costs the same however
big the profile gets. The page fetches every month and joins them, so it still reads as one history. `noRaw`
lists runs uploaded before raw uploads were kept; the page sends those again so they get a raw copy.

Steam IDs are never public. The Lambda gets the display name from Steam's `GetPlayerSummaries` API using the
key in SSM, and falls back to the public profile XML if the API call fails.

### Player addresses

A profile's address is its Steam name reduced to lowercase `a-z0-9`: "Mr. Bean!" becomes `/u/mrbean`. The
address is set on the first upload and never changes. A later player with the same name gets `mrbean-2`, then
`mrbean-3`, and so on. A name with nothing usable left, such as one written entirely in Japanese, becomes
`player`, `player-2`, and so on. Renaming on Steam updates the name shown on the profile, not the address.

### What an upload does

```mermaid
sequenceDiagram
    actor P as Player
    participant B as Browser (upload.js)
    participant S as Steam
    participant L as Ingest Lambda
    participant D as Data bucket
    participant R as Process Lambda

    P->>B: Upload runs
    B->>L: /auth/login
    L-->>B: redirect to Steam
    B->>S: OpenID checkid_setup
    S-->>B: redirect to /auth/callback with signed openid.* params
    B->>L: /auth/callback
    L->>S: check_authentication
    S-->>L: is_valid
    L-->>B: session cookie, redirect to /upload
    P->>B: picks the history folder
    Note over B: reads .run files locally, drops runs<br/>the profile already has, gzips NDJSON
    B->>L: POST /auth/upload (session cookie)
    Note over L: per-IP limit, cooldown
    L-->>B: presigned POST for one raw/ object, upload id
    B->>D: POST the gzip'd runs
    D->>R: object created (raw/)
    Note over R: parse with run.py, validate,<br/>sort by month, dedupe by start time
    R->>S: display name (Web API, else profile XML)
    R->>D: conditional writes: month files, summary, index, stats
    R->>D: users/_uploads/<id> (the result)
    B->>D: polls users/_uploads/<id>
    B-->>P: result + link to /u/<slug>
```

1. **Sign in.** "Upload runs" in the site bar (or the home page's button) opens the Upload page, and its button
   sends you through `/auth/login` to Steam's OpenID login. Steam redirects back to `/auth/callback` with signed
   `openid.*` parameters, which the ingest Lambda checks with Steam once. It then sets a signed, HttpOnly session
   cookie good for 30 days, the same one feedback uses. The Upload page is the same page signed in or out: signed
   in, the upload panel takes the sign-in button's place (`site/upload.js`), and the note about the Workshop mod
   stays above it either way.
2. **Pick the folder.** The browser reads the `.run` files locally and drops runs your profile already has. It
   knows your profile from an earlier upload in this browser, or else from the ingest Lambda's answer. It gzips
   the rest as NDJSON (one run per line).
3. **Get an upload URL.** The ingest Lambda checks the per-IP limit (on the address CloudFront saw, so a direct call can't fake it), checks the session cookie and that the request came from the site, and enforces a 60-second cooldown per
   Steam account. It answers with a presigned POST, good for 10 minutes, for one new `raw/` object of up to
   100 MB, plus the upload's id. It never sees your runs.
4. **Send.** The browser POSTs the file straight to S3.
5. **Process.** S3 invokes the process Lambda, which:
   - stream-decompresses the upload and parses each run with `run.py`;
   - rejects any run containing a string outside `[A-Za-z0-9_.-]`, because profiles are rendered in other
     people's browsers;
   - sorts the runs by month on local disk, then merges each month into its file by start time with a
     conditional S3 write, so two simultaneous uploads can't lose each other's runs. Only the months the upload
     touches are read or written;
   - looks up your current Steam name; on a first upload, it claims your address with a must-not-exist write,
     so two new players with the same name can't both get it;
   - writes the profile summary, updates the home page's player list, and adds the new runs, and only those,
     to the site-wide stats;
   - writes the upload's result.

   An upload with no runs in it at all is deleted. Every other upload is kept, so profiles can be rebuilt after
   a parser fix.
6. **Result.** The page polls for the result and shows the counts and a link to your profile. If processing
   fails, Lambda retries it twice; after that the failure Lambda writes a failed result, so the page says so.
   The browser remembers your address for next time.

Upload limits, from the top of `handler.py`:

| Limit | Value |
|-------|-------|
| Sign-in age | 30 minutes (±5 minutes clock skew) |
| Upload URLs | 5 per IP address (per /64 for IPv6) per hour, and 60 seconds apart per Steam account |
| Upload URL lifetime | 10 minutes |
| Upload size | 100 MB gzip'd (~35,000 runs), enforced by S3 |
| Decompressed upload | 2 GB |
| Runs / months per upload | 20,000 / 240 |
| Runs per profile | no cap (stored a month at a time) |
| Strings in a run | `[A-Za-z0-9_.-]`, up to 80 characters |

### Mod uploads

Any Steam account can upload through a game mod instead (its own repo, [slay-my-stats-mod](https://github.com/johnstonjesse329/slay-my-stats-mod)), which
sends each run as it ends. The mod POSTs to the mod function's `/mod` path for a presigned S3 upload
with a 5 MiB compressed limit.

- **Who is playing.** Instead of the browser sign-in, the mod asks the Steam client the game is running under
  for a Web API ticket and sends it with the player's Steam ID. The mod Lambda has Steam confirm the ticket (`ISteamUserAuth/AuthenticateUserTicket`, with the same
  key as display names) and requires that the ticket is that player's. A ticket is only good for Slay the
  Spire 2 and for the name `slay-my-stats`, which the mod and the Lambda agree on.
- **The cord.** The mod has its own Lambda so it can be cut without touching the site. Stop it, and undo:

  ```sh
  aws lambda put-function-concurrency --function-name <ModIngestFunction> --reserved-concurrent-executions 0
  aws lambda put-function-concurrency --function-name <ModIngestFunction> --reserved-concurrent-executions 20
  ```

  The mod keeps its runs queued and tries again next launch. The budget kill switch sets it to 0 too. Undo with the second command: it puts the cap of 20 back, where deleting the setting would remove the cap.
- **Backfill.** At each launch the mod POSTs the same ticket to `/mod/runs` and gets back the `ts` of every
  run on the player's profile, read from the profile summary. It then uploads the runs from the game's normal
  (unmodded) history that aren't there, through `/mod` as usual, a batch at a time until the site has them all.
  `/mod/runs` hands out no upload and counts against no limit,
  but it's logged and alarmed like the rest of the path.
- **Limits** are looser, since the mod sends runs as they end, but still there in case a mod goes wrong. They're
  counted apart from the site's, so the mod never uses up an upload from the page.
- **Alarms** (production only). Every request on this path is logged with `"via": "mod"`. Two metric filters count them, and an
  alarm emails the alert address at 30 mod requests in 5 minutes, or 10 refused ones (a 401 or 403) in 15
  minutes. The budget kill switch still sits behind all of it.

| Limit | Value |
|-------|-------|
| Upload URLs | 5 seconds apart and 50 a day per Steam account; no per-IP limit |
| Upload size | 1 MB gzip'd (about 250 older runs) |
| Request body | 8 KB |
| Everything after the upload | the same as above |

Each run the mod sends carries one extra top-level key, `slay_my_stats_mod`: the mod's version and every mod
the game had loaded (`{"version", "mods": [{"id", "name", "version", "affects_gameplay"}]}`), since the game's
own run file says nothing about mods. The parser keeps each mod's id, version and whether it says it changes
gameplay, cut down to plain characters, as `mods` on the run. The run's header shows a "Modded" tag on those runs, with the mod
list on hover, and the shared filter bar has a Mods filter (All / Unmodded / Modded). A run uploaded from files has no such key, so a
run without the tag isn't known to be unmodded.

The same key can carry `help`: one entry for each card pick, shop, grid (remove, upgrade, transform) or map move the mod made a suggestion call for (`{"kind": "card", "shop", "grid" or "map", "floor", "options", ...}`, plus `act` on a map move). A card, shop or grid entry has `asked`: true when the player clicked the question mark on that screen, false when the mod only logged what it would have said (a missing `asked`, from older mods, means true; the parser keeps it on every such entry). A run whose raw card, shop or grid entries carry an explicit `asked` (the mod logged every draft screen when it opened, not only the clicked ones) gets `helpEvery: true`; the Overview's drafting-help chart counts those runs only, since on an older mod's run the default `asked: true` is not a click. It may also carry `call` (the model's suggestion: `pick`, an index into `options` or -1 for Skip, and `bars` 1 to 3), drawn as confidence bars after the suggested option, and `askedDiffers` (object) and `error` (string), kept and not shown. A card-like `options` entry is a card id, or `{"id", "upgrade", "mark"}` with `mark` green, yellow (a soft recommendation) or red (said not to); `skip: true` is a suggestion to skip. A map move lists `[row, col]` options, the next node of each shown route (`elites`, `safe`), the way to the nearest shop (`shop`) and the elites it warned about (`warned`). The parser keeps the marks as sent, and adds what was taken (from the run file where it can be joined, else the mod's own `taken`, kept as `modTaken`), `tookMarks`, `tookRed` and `followed` when something was recommended and the choice is known. The run's page lists them under **Suggestions** (open on desktop, closed on a phone), each option drawn in its mark's colour, with one total in the header (followed x of y for asked screens, and the same for not asked); screens the player did not ask about are listed too, muted with dashed edges, and counted apart. The counts and `followed` tallies cover asked screens only. It is a count of help asked for, not a score. The parser keeps every field the mod writes, as sent and whatever the kind (`run.HELP_LOG_FIELDS` lists them; `HelpLog.cs` in the mod repo is the source): the screens of kind `ancient` (the Neow or Ancient relic choice: `encounter`, `suggestion`, `weight`, `weights`, `bars`, `source`, `taken`, ...), a shop's or grid's `values` (the model's chance and 0-2 bars per option), every `call` field (`path`, `model_pick`, `model_bars`, `barred`, `rule`, `trigger`, ...), and a map's `hp`, `maxHp`, `band` and `eliteChecks`. A call with `src` ("bot" or "ours") is the pick that was shown and by whom: it has no `bars`, may carry `ours` (our own call when the bot's was shown) and `bot` (`kind`, `id`, `slot`, `net`, `ms`), and the parser adds `followedCall` (the taken item is the shown pick, Skip counts) to it on every kind, asked or not; the page shows that verdict and the shown pick as a suggested pick (the source is kept in the data, never drawn), and the same verdict on the floor's tile of the Timeline. The kinds `event`, `map_pick`, `rest`, `reward`, `treasure` and `card_select` (an out-of-combat card selection: `select`, `source`, `options`, `taken`) are kept whole like `ancient`; `bot` and `ours` sit at the entry's top level; a shop entry's `taken` lists every purchase (cards, relics, potions, `CARD_REMOVAL`) and its call is followed when the pick (or, at -1, the bot's `id`: the removal, a relic or a potion; otherwise leaving) is among them, and the mod's top-level `bot_health` counts are kept as the run's `botHealth`. Strings in an upload may hold only A-Z a-z 0-9 _ . - (a map node is sent as `x_y`, not `x,y`). The Suggestions panel draws card, shop, grid, map, ancient and those kinds; the rest is the owner's study data, read from the run database (`advice_asked`, and `advice_ancient` for the relic screens; a field with no column of its own lands in their `extra` column). A call the parser cannot read is kept as `callRaw`. Tests run real raw uploads (`infra/tests/fixtures/help_log`) through ingest and the database, and fail when `HelpLog.cs` writes a field the parser or the database does not know. The released mod does not send `help` yet.

A Custom Run (the game's `game_mode` of `custom`) carries `modifiers`, the ids of its rule changes (Sealed Deck, Hoarder, ...), kept as plain ids. Its header shows a gold "Custom" tag listing them on hover, and the shared filter bar's Modes checkboxes (Standard, Daily, Blitz, Dread, Custom) have a Custom box, unticked by default like Blitz; a box shows only once you have a run in that mode, and the Players buttons (All / Solo / Multi) split by party size. Saved filters from before the split map onto the new pair. Dread is on by default beside Standard, and a Dread run shows the game's Dread gem in the run list's Asc column in place of "A10", and the run header spells it out with a Dread tag instead. In the Ascension filter and the per-ascension tables Dread is its own rung after A10 (the gem beside its checkbox), so A10 no longer includes Dread runs. Custom runs stay on their own page of the run list and out of every site-wide pool (the home-page totals and the fight-demand cuts), since their rules make them poor comparisons to normal games.

#### Upload config (what the mod uploads)

The mod keeps its settings in `config.json` in `%APPDATA%\SlayTheSpire2\SlayMyStats` (the same file that holds `carry_progress`). The mod creates it with
the defaults below if it's missing, and re-reads it before every upload batch, so a change applies without restarting the game.

- `uploadsEnabled` (default `true`): `false` stops all uploads. Turn it back on and the mod uploads whatever it skipped.
- `profiles` (default `"all"`): `"all"`, or a list of profiles; only runs from these upload.
- `shareMultiplayerIds` (default `true`): `false` strips multiplayer partners' Steam IDs from a run before it's sent (your own stays, so the site can tell which player you are) and sends `multiplayerIdsShared: false` with it.

```json
{
  "uploadsEnabled": true,
  "profiles": ["profile1"],
  "shareMultiplayerIds": true
}
```

A run the config skips isn't marked as uploaded, so the next backfill sends it once the config allows it. If the file doesn't parse, **nothing uploads** until
it does: the mod shows a main-menu notice (where it can show UI), writes the exact error to `slay-my-stats-config-error.txt` next to the config (deleted
once the config parses), and logs it.

The site keeps each multiplayer run's `multiplayerIdsShared` (`true` when the upload doesn't say, as with a `.run` file from the Upload page) on the run itself,
and links a co-op run to the other players' copies only where both shared their IDs (below).

#### Co-op links

Everyone in a co-op game saves their own copy of it. The copies share the seed, and since the party shares one map,
the same characters in the same order, ascension, mode, result and floor. Each one's start time is that player's own
PC clock, so they start seconds apart when the clocks agree (up to about 30 seen so far) and by anything when one is
off. What ties them together for certain is the party's Steam IDs, which a copy carries only when its uploader shared them.

- **At upload** the process Lambda lists each co-op run whose IDs were shared in the private `coop/<seed>.json.gz`,
  with the party's Steam IDs (as compared after rounding through a float64, which some game builds write them as), the
  uploader's party slot and the shared fields above. Copies with the same Steam IDs, seed and shared fields are one game
  when each player has one such copy, whatever their clocks say (within six hours). Another group on the same daily seed,
  or the same friends on different characters, don't match.
- **The same group on the same seed more than once.** Different results already tell those attempts apart. Ones that
  ended the same way are paired by start time, corrected by how far apart the two players' clocks have been on their
  other linked games (the median), and each pair has to be the nearest for both copies by at least a minute over the
  runner-up. Anything less clear stays unlinked: a missing link is better than one to the wrong attempt.
- It then rewrites the public `users/<slug>/_coop.json.gz` of everyone in those games, so whoever uploads last links
  every copy, and it doesn't matter who uploads first or whether the others had a profile yet. The public file names
  profiles and party slots only, never a Steam ID.
- **No link without both.** A copy whose uploader turned `shareMultiplayerIds` off isn't listed (and one sent again with
  it off is taken off), so neither side shows a link to it.
- `tools/rebuild_profiles.py`, `remove_runs.py` and `remove_profile.py` keep the index and the links in step; a run
  or profile taken off the site takes its links with it.
- **On the page**, `site/boot.js` fetches the links file with the profile (revalidated every visit, since a partner's
  upload changes it) and the player list for the partners' current names. The run's header shows a Party line:
  a tab for the profile's own player and one for each partner. A partner's tab fetches that partner's
  copy (their profile summary, then the month file holding it) and shows it in place, with a link to
  `/u/<partner>#detail/<their ts>`. The tab goes in the address (`#detail/<ts>/<partner>` or `#detail/<ts>/all`), so a
  copied link or a reload keeps it. **Played with** above the
  run list (Runs page only, like the archetype tags) keeps the runs that every picked player is linked to; filtering is
  by name, since Steam IDs are never public.

### Held runs

A reference for investigated missing IDs is kept in [tools/held-run-sources.md](tools/held-run-sources.md).

A run that names a character, card, relic or event the game data doesn't have is held: it's left out of the profile
and the stats, but kept in `raw/` like every upload. That helps remove modded characters and runs with
content that materially alter the stats for the site.

The list of what's known is cut from `card_data.json` and `relic_data.json` when the Lambda is bundled
(`tools/build_known_ids.py`), with the events in `event_catalog.json` and the Ancients, plus `tools/retired_ids.json`: content the game has since removed, which older
runs still carry. Only add to that file what the game's own files (`sts2.dll` at the game data's build) no
longer have; not seeing something in runs proves nothing. A bundle made without the game data holds nothing.
The check is a lookup of each ID in the run against that list, so it adds next to nothing to processing.

The upload's result counts the held runs and names the top IDs; the page tells the player, and they're
reported for trends. `tools/find_unknown_ids.py --bucket slay-my-stats-data` lists every one in `raw/`, with
the players and builds. After a patch, refresh the game data and deploy. If the parser version, the stats layout (`PICK_SLOTS` and its siblings in the ingest handler), the log reading
(`DERIVATION_VERSION`, bumped when `derive_telemetry.py`, `measured.py` or `records.py` change what a run publishes; a test
pins their text) or the accepted ID
list changed, the deploy runs `tools/rebuild_profiles.py --all` and `tools/rebuild_stats.py`; a changed log reading also
runs `tools/rebuild_profiles.py --measured --all` first, which re-reads every stored log and replaces (or removes) each
run's per-floor numbers and records. Each stage records
its own last successful rebuild in its private data bucket. The first deploy without a record rebuilds once.
A failed rebuild leaves the previous record in place so the next deploy can retry. Runs that the updated list
accepts become visible, including when a player had no profile because every run was held.

### Site-wide stats

The home page shows stats across every player's runs, solo and multiplayer side by side (solo leaves out
daily, Blitz and Custom runs; Dread counts, since it is standard rules at a higher difficulty. Matches the dashboard's default Modes with Players set to Solo): win rate for each and by character; the uncommon and
rarer cards and the relics with the best win rates (at least 10 runs each); and the fights that end the most
runs. A card, relic or fight carries a Solo lane and a striped Multi lane under its name -- the two are
judged apart, since what a card or relic is worth differs between them -- while its place in the list is
the two modes together. It shows everybody's totals only, never one player's record. The rankings are drawn
as the same bar lanes as a player's Overview.

Every figure is a running total: `[runs, wins]` pairs, counts, minutes, and best-so-far records. The process
Lambda tallies just the runs an upload added and adds that onto `users/_stats.json.gz` with a conditional
write. No one's history is ever reread, and a duplicate run is never counted twice. The file holds raw
counts for every card and relic, around 11 KB for 660 runs, so the page does the ranking and its thresholds
can change without recounting. It also counts each character's card and relic picks, and how many were shop
buys, for the All players favorites on the Cards and Relics pages, plus how often each was offered and how often a skipped
offer went on to win, for the "All" columns of the card and relic pick rate tables (the file's `pickSlots` says which layout
it has; a file counted before offers were kept has none, and the page then leaves those columns out until
`tools/rebuild_stats.py` recounts it). The same file holds each event's visits and options taken (`picks[char].events`, with
`eventsVersion`), for the Events page's All players column, hidden until a recount.
An Ancient node a profile lists as only the relic taken (profiles from before parser v8, whose runs have no raw copy) is
left out of those offer, pick and skip counts, on the site and in the player's own table: counted, it would read as a pick every time
and a skip never. Changing that rule bumps `OFFERS_VERSION`, which makes the next deploy recount.
A relic an Ancient's pick hands over (a Capsule's contents, and Touch of Orobas' upgraded starter relic) is a pick
with no offer: marked `granted`, counted as obtained but never as offered or skipped (`run.ancient_handed_over` is the one rule, with
`ancientHandedOver` in `js/data.js` as its page twin for profiles parsed before parser v19; the seed files carry the flag).

The Seeds page's All players toggle searches every player's seeds. Each player's `_seeds.json.gz` (about 480 bytes
a run) is added to by their uploads and fetched only when the toggle is switched on; opening another player's
seed then loads their month file for the final deck.

The update is best effort, like the player list. `tools/rebuild_stats.py` recounts everything from the
profiles: run it by hand after adding a new figure, removing or rebuilding a profile, or if an update was
missed.

### Page views

Each page, tab and run the site shows asks for `/seen.txt` once, its query naming what was shown:
`?p=/u/<slug>&t=cards`, or `&t=detail&r=<run ts>` on Run Detail (`noteView` in `site/boot.js`, called from
`showPage` and `syncRunHash`). Nothing reads the reply and the browser keeps nothing; the request is only there so
CloudFront's access logs record it. The 8 AM digest then counts the day's requests
(`infra/lambda/ingest/views.py`), keeps the counts in `analytics/views/<day>.json.gz`, and adds a **Page views**
section to its email: views by page and by tab, yesterday and over the last week, the top player pages and runs,
and where page loads came from. The paths and tab names come from the requests themselves, so a new page in
`site/pages/` or a new tab in `PAGES` is counted from the day it ships; anything that doesn't look like a path or
a name is dropped. No addresses or user agents are kept, and the owner's own visits count like anyone's.

It costs nothing beyond what was already running: the pings are cached at the edge and the logs were already kept.
The day's total views and visitors also go to CloudWatch as two metrics (eight of the free ten) and show on the
dashboard's **Page views and visitors** graph; the per-page and per-tab counts stay in the files. The numbers are a day old, and standard logs are best-effort, so a few requests
can be missing. `tools/visit_sources.py` reads the same logs by hand, for page-load sources over a longer span.

### Maintenance tools

`python tools/rebuild.py --env gamma|prod` rebuilds every profile and recounts the stats in AWS, in the rebuild
Lambda. A second pass only refreshes every player's multiplayer links (nothing is re-parsed): the links of games with
ambiguous copies use the clock gaps learned from the games the first pass linked (`--passes 1` skips it) (60 players at a time, the rebuild worker's own cap, so uploads keep theirs; the stats recount is also split across the workers, one player each, and merged in the coordinator; it prints the five slowest players with their per-step timings); `--steam-id <id>` limits it
to one player, `--stats-only` skips the rebuild, `--dry-run` writes nothing. It runs the code deployed on that stage.
The tools below are the offline fallback: they work on `local_data/` (the dev server's store), or on the live bucket
with `--bucket slay-my-stats-data` (needs AWS credentials). Each has `--dry-run`.

- `tools/rebuild_profiles.py` re-parses players' kept uploads after a fix to `run.py`'s parser. Bump
  `run.PARSER_VERSION` with the fix, then `--stale` rebuilds the profiles an older parser built. `--all`
  rebuilds every profile, and brings in held runs the game data now knows (see "Held runs").
  `--scoped` is what the deploy runs: it rebuilds only the profiles the change can affect (a profile's build stamp,
  `PARSER_SCOPES` and the known-ID diff in `tools/rebuild_scope.py`), advances the rest without re-parsing, and rebuilds
  whatever it cannot vouch for. Declare a scope there whenever you bump `PARSER_VERSION`; no entry rebuilds everyone.
- `tools/rebuild_profiles.py --measured` writes `measured` (per-floor energy and cards, for the Keeping Up chart)
  onto runs uploaded before the Lambda worked it out, from their stored event logs, without re-parsing the runs. It
  is the one way to re-derive them after the reading changes (it also re-reads each run's `records`, and removes
  `measured` and `records` a log no longer gives). In a co-op fight with support recorded, each row also
  carries `turnPeakBySlot` (per directed pair, the most damage and block one player added for another within one turn,
  with that turn) and `cardsGivenBySlot` (cards a seat
  generated into or handed to another seat, each card once); a turn is the number the `turn0` events carry. Old
  logs have none of these keys. A full rebuild (`tools/rebuild.py`) re-reads each raw upload's own log; runs with no
  raw copy need `--measured --all` to pick them up from the stored telemetry.
- Run records (`run.records`, peaks from the mod's event log) and win badges (`run.badges`, from the .run file) are
  worked out at upload by `infra/lambda/ingest/records.py` for every player whose mod sends its log. Runs from before
  that get them on the next `tools/rebuild_profiles.py --all` (the kept upload has both). The badge art and text are
  baked by `tools/bake_badge_art.py` (`ui_icons/badges/`, `badge_catalog.json`).
- `tools/remove_profile.py --slug <slug>` takes a profile off the site. The player's next upload starts a fresh
  one. Add `--raw` to delete their kept uploads too.
- `tools/remove_runs.py --slug <slug> --ts <ts> [--ts ...]` takes single runs off a profile (mod test runs, say):
  month files, kept raw uploads and telemetry, so a rebuild can't bring them back. `--dry-run` lists first. Delete the
  `.run` file from the game's history folder too, or the next upload sends it again.
- `tools/rebuild_stats.py` recounts the site-wide stats and rewrites every player's seed file. Run it after any of the above
  (`tools/rebuild.py` does, unless `--dry-run`).
- `tools/seed_gamma.py` copies prod's run data into gamma's bucket as prod built it (adds only, never deletes). The
  process Lambda fires on uploads only, so the copied raw uploads aren't processed again. `--rebuild` then rebuilds
  gamma's profiles and stats with the code deployed on gamma (`--local` runs the checkout's own instead), so a change can be checked on gamma against real data;
  `--no-copy` only rebuilds.

## Development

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
    check -- yes --> export["export the pushed commit<br/>to local_data/deploy-build/"] --> diff["cdk diff"]
    diff -- "changes" --> ask{"Deploy these<br/>infra changes? y/N<br/>(asked after the push landed)"}
    ask -- N --> abort2["deploy declined"]
    ask -- y --> deploy["cdk deploy"] --> smoke
    diff -- "no differences" --> smoke
    smoke{"ingest function answers an<br/>empty POST below 500?"} -- no --> abort3["push aborted"]
    smoke -- yes --> build
    build["build_site.py<br/>(ingest URL from stack outputs)"] --> upload["Write build.json (commit, time, stage, dirty),<br/>then upload changed site files and art<br/>using top-level S3 ETags<br/>and the stage's art manifest"]
    upload --> inval["prod: CloudFront invalidation of the changed<br/>files that keep their name (/* past 10)"]
    inval --> visit{"tools/smoke_site.py: the site loads<br/>for a visitor, fast, with other hosts hanging?"}
    visit -- no --> abort4["deploy fails"]
    visit -- yes --> done["Deployed &lt;sha7&gt;."]
```

Any change to `run.py` or the handler shows up in `cdk diff` as new code for the Lambdas, since they bundle
both, along with `measured.py`, `tools/power_curve/derive_telemetry.py`, a card-cost table cut from your local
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
a note. Run it by hand with `python tools/smoke_site.py [host] [--player slug] [--browser]`.
Every step is timed. When a deploy ends, passed or failed, it prints a table (step, status of ok, failed,
warned or skipped, time, note; then the total) and appends one JSON line to `local_data/deploy-timings.jsonl`
in the main checkout: stage, commit, whether it came from a "commit export", a "clean working tree" or a "dirty working tree", the total,
the failed step and each step's seconds. The cdk synthesis time (which includes bundling the Lambda layers) is
listed under the cdk step that ran it. The rebuild gate says why a profile rebuild did or didn't run. A problem
writing the log only warns. A profile rebuild (`rebuild_profiles.py`) names any profile that still failed by
slug, never by Steam ID; S3 clients retry InternalError and SlowDown with backoff (eight attempts) first.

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
- `cdk bootstrap` for the account and region.

### Release train

Feature work ends with `python tools/release.py ready <branch> --summary "..."` (the branch is pushed and cut from
`origin/main`); it never touches gamma or prod. One release session runs `python tools/release.py train`, which builds
one candidate (`train/<id>`, each ready branch merged onto `origin/main`, conflicting or failing ones bounced with a
reason), then ships it with `ship.py gamma` from the candidate's worktree. `ship.py` refuses anything that is not the
active candidate's tip; for prod the owner approves that exact sha (`--confirm-prod <sha7>`), and a subset is a new
candidate. The queue lives in the git common dir (`release-queue.json`), never in a commit. `python tools/release.py
--help` has the whole workflow; `SHIP_ALLOW_ADHOC=1` skips the check for humans only.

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

## Refreshing game data

After a game update, run `python tools/refresh_game_data.py`. Its requirements are in
`tools/requirements.txt`. `--check` verifies without changing anything, and `--stale` reports whether the
installed game is newer than the committed assets.

A whole patch is two commands, run from the repo folder with the Python that has `pythonnet` (`infra\.venv`):

```powershell
python tools/refresh_game_data.py --worktree refresh-vNNN
python tools/refresh_game_data.py --sync-to-repo ..\smst-wt-refresh-vNNN --apply
```

The first creates `../smst-wt-refresh-vNNN` from a fresh `origin/gamma`, copies the ignored inputs in (art
folders including `enchantment_images/`, `card_chrome/` and the data JSONs), and runs the refresh there. It
stops early if `pythonnet` is missing, carries cards the game removed forward (their last entry, faces,
portraits and thumbnails) so old runs still render, stops if a field vanished from many entries
(`--allow-vanished` continues), and re-records `tools/art_manifest.json` for the refreshed art folders only.
The second copies the refreshed art and data into the repo folder, saving every replaced or removed file
in a `slay-my-stats-sync-backup-<time>` folder beside it, then checks the art against the manifest. Without
`--apply` it only lists what it would do.

```mermaid
flowchart TB
    pck["game .pck"] -- "GDRE Tools" --> rec[("pck_recover_full/<br/>(ignored)")]
    dll["sts2.dll"]
    rec --> portraits["downscale_portraits.py"]
    rec --> art["downscale_art.py"]
    rec --> chrome["bake_card_chrome.py"]
    rec --> extract["extract_card_data.py<br/>(pythonnet)"]
    dll --> extract
    portraits --> cp["card_portraits/"]
    art --> ra["relic_images/<br/>potion_images/<br/>node_icons/<br/>event_images/"]
    chrome --> cc["card_chrome/"]
    extract --> json["card_data.json<br/>relic_data.json<br/>potion_data.json<br/>(structure + imagePath)"]
    game2["Godot 4.5 .NET<br/>+ pck_recover_full/"] --> export["export_game_data.py"]
    export --> gjson["card_game_data.json<br/>(all of it, as the game renders it)"]
    gjson --> imp["import_game_data.py"]
    json --> imp
    imp --> json2["card_data.json<br/>relic_data.json<br/>potion_data.json<br/>card_variants.json<br/>enchantments_data.json"]
    export --> cf["card_final/ (rendered by the game's own card scene)"]
    json2 -.-> prov["data_provenance.json"]
```

It recovers the game's `.pck` with [GDRE Tools](https://github.com/GDRETools/gdsdecomp/releases), then
re-extracts card, relic and potion data from the game DLL. Next it re-bakes card art and chrome, and checks
that everything came from the same build. The map art of the header band (`ui_icons/map_scroll.webp`) is baked
separately by `tools/bake_map_background.py`. The run page's Map by Act art (each act's scroll, path dots,
node icons, visited circle, Ancients and bosses, in `ui_icons/map/`) is baked by `tools/bake_act_map_art.py`.
The OP board's record icons (attack intents and the Block shield, `ui_icons/stat_*.png`) are baked by `tools/bake_stat_icons.py`.
Three bosses are animated skeletons on the map; `tools/render_spine_bosses.html` renders them to still frames first
and passes them in with `--spine` (steps in its header).

The fight tooltips show the monsters you meet. `tools/render_encounter_art.py` reads every encounter the game
ships out of the extraction (`tools/encounter_manifest.py`: roster, skeleton, scale, skin and slot position),
draws each fight with the game's own Spine skeletons in a small Godot project (`tools/encounter_art_project/`,
run by `tools/godot/`), and writes one trimmed webp per fight to `encounter_art/`. Unlike the other art those
are committed, since the extraction is gitignored and ~3 GB. A fight the game has removed simply has no
picture, and the tooltip drops the image rather than showing a broken one.

If a monster bakes as detached or missing pieces, check its game-side `SetupSkins` and VFX initialization
for a second Spine track. Keep the base idle animation on track 0 and add the combat overlay on track 1 in
`IDLE_OVERLAYS` in `tools/encounter_art_project/render_groups.gd`. Aeonglass needs `_track1/rings_normal`
to assemble its rings around the hourglass. Vantom uses `_tracks/charged_1` and Soul Nexus uses
`tracks/writhe`. Review the WebPs at tooltip size after baking. The `TOOLTIP_FRAMES` in
`tools/render_encounter_art.py` keep the Soul Nexus and Infested Prisms bodies prominent in the preview.
Check combat skin setup too. Skulking Colony needs the `normal` skin that the game applies when Phobia
Mode is off. Record it in `COMBAT_SKINS` so future bakes include the body and limbs.

The other baked art is ignored, and `tools/art_manifest.json` (tracked) lists those served files and their SHA-256 digests. Each bake
script records what it wrote there, so a re-bake shows up in `git diff`; commit it with the change. The bake scripts
refuse to run from a checkout behind `origin/gamma`, and `tools/deploy.py` and `tools/serve_site.py` refuse to run
when the art on disk differs from the manifest (`python tools/art_manifest.py` lists the differences). Card faces
are 332x454, the size the game's exporter renders.

Each refresh keeps a copy of the card, relic and potion data in `local_data/game_data/<version>/` (and the
per-build snapshot below), and
`tools/diff_game_data.py` writes what changed since the previous version to
`local_data/game_data/changes_<old>_to_<new>.txt`. If a field vanished from most entries (a tooling
regression, not a patch) the report opens with that and the command exits non-zero unless
`--allow-vanished` is passed.

### Game data per build

A run is drawn with the game data of the build it was played on (costs, text, art), not today's.
Each refresh also snapshots its build (`tools/game_builds.py`, run by `tools/refresh_game_data.py`):

- `game_art/<hash>.<ext>`: every card face, portrait, relic, potion and enchantment image and their
  thumbnails, named by a hash of the bytes the site serves. Stored once, never changed, never deleted
  (a catalog of any build may name it). `tools/deploy.py` uploads it with the other art, before any catalog.
- `game_builds/<build>.json`: that build's card / relic / potion / enchantment data and art maps, art as
  `/game_art/<hash>` URLs. Both folders are ignored, like the other baked game data; a patch's refresh
  adds to them, and `--sync-to-repo` copies them back without removing anything.

`build_site.py` publishes each snapshot as `catalog-<build>.<hash>.json` and the index `builds.json`
(build -> catalog, which builds are beta). `catalog.json` stays the latest data, for the aggregate pages.
On the Detail tab (`js/game-builds.js`) a run is drawn with, in order: its own build exactly; the
approximate catalog that `tools/game_builds_policy.json` maps its build to (the owner approves each
mapping by writing it there); else the latest catalog. The
last two show an "Approximate" tag on the run (a data-only snapshot has exact data and borrows art with no tag), and an approximate catalog only draws: nothing that
feeds statistics or advice reads it. The first snapshot is v0.114.0; earlier patches' data was only ever
kept as JSON (`local_data/game_data/`), without art.

Beta builds (listed in the policy file) are normal builds: their runs start ticked in the build
filter and count everywhere (profile, aggregates, benchmark, showcase, `solo_standard`). `tools/run_db.py`
marks them `runs.beta` as information only; `tools/check_beta_not_filtering.py` fails when code reads the
beta list to leave runs out. The mod's optional `slay_my_stats_mod.installed_game_version` is stored as
`installedGameVersion` / `runs.installed_game_version`, apart from the run's own `build`, which it never replaces.

A run is never hidden for its game version. A run from a build with no snapshot is published and counted
like any other; a new card, relic or character on it is kept and drawn as a placeholder (only a run that lists
a gameplay-changing mod, or a hand upload naming unknown IDs on a build that does have a snapshot, is still
held for its IDs). Whether the version is real is a label: a run is `versionStatus` "confirmed" when the
bundle has its snapshot or an approved mapping, when a mod upload reported it with a Steam build id that Steam
lists as the current build of a public branch (`public` or `public-beta`; asked once per build id, at ingest, from
`https://api.steamcmd.net/v1/info/2868840`), or when a deploy sealed it from the real game files; otherwise
the run page shows an "Unverified" tag. The registry behind it is `builds/registry.json` in the data bucket
(`infra/lambda/ingest/builds.py`, grow-only; a Steam build id already paired with another version is a
conflict that confirms nothing and shows in the daily digest). Since-change card counts skip a build with no
snapshot until it deploys. `python tools/game_builds.py --check` (run by every deploy, before
the build) fails when an approved mapping points at no snapshot, when a snapshot's art file is missing or changed, or when the build the current game data came
from has no snapshot. It only warns, with run counts, about an ingested build (from the local run database) that has neither a catalog nor a mapping: those builds are left alone and their runs count as `unknown_build`. Draft wording for the "Approximate" tag and its tooltip is in `js/game-builds.js`.

The ingest Lambda bundle carries one compact card table per game build (`measured_cards.json` for costs and junk, `pick_cards.json` for the pick screens; `tools/game_data_resolver.py` `per_build_tables`, deduped by payload version) and resolves each run by its own build. A run of an unmatched build is `unknown_build` there: its rows leave out what needs card data (`listPrice`, `junk`, ...) and carry `unknownBuild`, and its pick screens are skipped (`pickData: unknown_build`); nothing falls back to the current data. `tools/power_curve/power_curve.py` (`use_build`, raises `UnknownBuild`) and `archetypes.py` read the run's own build the same way.

**The top level is always the newest stable build.** The files every consumer reads as "current" (`card_data.json`, `relic_data.json`, `potion_data.json`, `card_variants.json`, `enchantments_data.json`, `card_game_data.json`, `data_provenance.json`, `card_final/`, `card_portraits/`, `relic_images/`, `potion_images/`, `enchantment_images/`, `thumbs/`) equal the newest non-beta snapshot (version order, beta list in the policy file). Each snapshot stores them byte for byte (its `toplevel` section), so `python tools/game_builds.py --materialise` rebuilds them from it. A refresh on a beta build writes only its snapshot, then materialises the stable build back. The guard (`--check`, and `tools/deploy.py` before the build and again once the export is borrowed) fails when any file there is missing, different or extra, or when the newest stable snapshot is incomplete. Taking a build off the beta list promotes it at the next `--materialise`, only if its snapshot is complete (otherwise it fails and touches nothing). The ingest known-ID list is the union over every snapshot, beta included (`tools/build_known_ids.py`). A snapshot made before this section existed is rebuilt from its own data with `--snapshot <build> --force [--from-root <checkout>]`.

Production's Keeping Up charts refresh their benchmark daily at 4:30 a.m. Central.
EventBridge Scheduler invokes the benchmark Lambda in the production stack. It reads the
production raw uploads for runs currently published on the site and writes aggregate results
to `users/_fight-demand.json.gz`, including how many solo runs of each character got each run rating, by tier,
for the Overview's "Run readings by character" chart.
It keeps a private cache of each upload's parsed fights (`cache/benchmark-uploads.json.gz`, not served by the site), so a night's run only reads the uploads it hasn't seen.
The cache rebuilds itself after a change to the parsing code.
The same refresh publishes `users/_op-runs.json.gz`, every OP win of every published profile with what its tile shows (character, ascension, final deck and relics, turn records; the tile counts the deck's cards beside the records, kept per upload in the same cache), which the OP runs page (`/op-runs`, `site/pages/op-runs.html`) draws with the profile OP board's tiles (`js/op-board.js`). The page shows Standard and Dread runs unless Daily, Blitz or Custom is picked from its mode menu (`?mode=daily`), and the Players page's OP count covers the same two modes. All / Solo / Multi buttons narrow it to solo or multiplayer runs (`?players=solo`). A run tile and its player's name open in a new tab, as do a player's name and OP count on the Players page. The home page's Runs worth a look leads with the three newest of these runs as the same tiles (one on a phone), following its All runs / Solo / Multiplayer switch.
The same refresh publishes the mod's snapshot under `mod/v1/` (`mod_pack.py`), with the synergy file and the advice file it names. A changed `mod_advice.json` rides in the Lambda bundle at deploy and is published by the next refresh (or `{"only":"mod_pack"}`).
Each run the mod uploads names the snapshot it was rated on (`slay_my_stats_mod.health.snapshot`); the process Lambda compares it with `mod/v1/pack.meta.json.gz` and keeps a private note per upload (`snapshots.py`). It is reported for trends. Nothing of it is on a public page, file or profile, and it never delays or refuses an upload.
It also hands the card-reward screens of won runs rated OP, Hype or Mid (solo, standard, on each character's current
card balance, `pick_screens.py`) to the pick model Lambda (`infra/lambda/pick_model/train.py`, with scikit-learn in a
layer), which trains the model and publishes `mod/v1/picks.json.gz` with each character's accuracy on held-out runs, plus the confidence tiers
(`tiers.likely`, and `tierRight`: how often each of the 3, 2 and 1 bar suggestions was right on held-out runs) and a private copy under `cache/pick-models/`.
The mod downloads it daily beside the snapshot; a mod release carries a starter copy.
To rebuild only that snapshot from the saved benchmark and totals, invoke the benchmark Lambda with
`aws lambda invoke --function-name <benchmark fn> --payload '{"only":"mod_pack"}' --cli-binary-format raw-in-base64-out out.json`.
Profile pages use those results when available.
Gamma can preview the same aggregate at that path in its own data bucket. Its benchmark
stays at the last preview until it is refreshed manually. `python tools/build_mod_pack.py --gamma`
publishes gamma's mod snapshot from its own data.

The site build also carries a fallback benchmark (`fight_demand.json`). Pull the live one with `python tools/refresh_fight_demand.py` (read-only S3; `tools/preview.py` and `tools/deploy.py` do it for you, and `build_site.py` refuses a copy older than 3 days unless `SMS_ALLOW_STALE_CUTOFFS=1`). To recompute it from the runs instead, after the game-data refresh:
`python tools/power_curve/fight_demand.py` (writes `fight_demand.json` without the `fetched` stamp, so the build then needs `SMS_ALLOW_STALE_CUTOFFS=1`), which also reads the runs in
`tools/power_curve/gamma_raw/`. Without it the charts are hidden. It also records how many enemies each
encounter fields, from the opening line-up the run files list, which the charts show as a two-icon depth stack (the
icon with a smaller, fainter copy behind it; bosses keep one icon) on a fight's floor, and the hover box names ("3 enemies"). Their energy and cards chart also needs
`python tools/power_curve/export_measured.py` (writes `measured_runs.json`) for logs on this machine. Runs uploaded
through the site carry the same numbers as `measured`, worked out when they were uploaded. It shows only on runs
with an event log. The "Keeping up, fight by fight" chart uses the same `fight_demand.json` and needs nothing else:
it reads each fight's damage taken and turns against the average win on that fight, and ticks the floors that
changed the deck. The offline deck-strength tools need `python tools/extract_power_data.py`, then
`python tools/power_curve/export_strength.py` (writes `deck_strength.json`); nothing on the site reads those.

Text and images are not re-derived, though — that was measurably wrong. Earlier versions re-implemented the
game's text grammar and composited each card in Pillow, which read Tank's 1.5x damage multiplier as an int
(its card said "Take 0% more damage" where the game says 50%) and dropped grammar the game supports.
`tools/export_game_data.py` asks the game instead: it installs the exporter (`tools/ExportCards.cs`, an autoload
that is inert unless `EXPORT_CARDS=1`) into the recovered project in `pck_recover_full/`, builds and runs it,
and it formats every description with the game's own formatters and renders each card through the game's own
card scene. The source lives in this repo because the recovery is rebuilt on every game update. Then
`tools/import_game_data.py` folds the result into the data files above. It needs the **Godot 4.5 .NET** editor
(the non-.NET build cannot run the game's C#) and refuses to copy an export that this run didn't write.
`tools/bake_finished_cards.py` and the hand-ported grammar are kept only as a fallback.

## Contributing

Issues, bug reports and ideas are welcome, so open one! PRs I'll take case by case... this is a passion project
and I'd like to keep steering it, so for anything bigger than a fix, open an issue first so we can talk it over.

## License

Copyright (C) 2026 Jesse Johnston.

The code is licensed under the [MIT License](LICENSE): you can use, change and share it, including
commercially, as long as you keep the copyright notice and license text.

The license covers the code only. The game's art, card data and other assets the site shows are Mega Crit's,
from Slay the Spire 2, and aren't included in this repository. This is a fan project, not affiliated with or endorsed by Mega Crit.
