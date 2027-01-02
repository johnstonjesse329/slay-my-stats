# How it fits together

Part of the [README](../README.md) docs.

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
`users/<slug>.json.gz`, then a file per month of runs), and the dashboard code computes every stat in the browser. The first page is drawn as the script runs. After that, a tapped tab or run is marked at once with a
spinner and drawn a frame later (`openDraw` in `js/page-nav.js`), so a heavy page never holds up the answer to the tap. A newly opened run shows its header first and then one section per task in page order, the floor charts last (`startRunQueue` in `js/run-detail.js`); a link to a run asks for that run's game data as soon as its month file is in (`catalogChoice` in `site/boot.js`), and a run on the latest build uses the data the page already has.

**Uploads appear on the next page load.** The browser sends new runs straight to S3, and a Lambda parses them with
`run.py` and writes them into the player's month files; there's no build step. The profile summary is never cached by
CloudFront, and the browser checks for a newer copy on every visit, so a new upload shows up right away. If nothing changed, that check returns a few
hundred bytes. Month files keep their address when rewritten: on each visit the page asks for the file's version with a
`HEAD`, then requests it at `?v=<ETag>`, which the browser may keep, so only a month that changed is downloaded again.
Anything reading a month file must go through `fetchMonth` (`site/boot.js`), never a plain default-cached fetch of the
address without `?v=`, because browsers hold old one-year copies of that address. The built files (`app`, `catalog`, `boot`,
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

![AWS architecture: Route 53 and CloudFront in front of two S3 buckets; an ingest Lambda that verifies the Steam sign-in and hands out upload URLs; a process Lambda that merges uploads, with a failure Lambda behind it; a budget kill switch; and a daily digest Lambda](../images/aws-architecture.png)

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
| **Data bucket** `slay-my-stats-data` | Private (CloudFront OAC for `users/*` and `mod/*` only). **Retained** if the stack is deleted (gamma too). Production's is versioned (gamma's is suspended): old versions outside `feedback/` expire after 30 days, or 1 day for the site-wide stats, the nightly caches and the temporary recount files (`rebuild-tmp/`), which can be rebuilt. CORS for `https://slay-my-stats.com` POSTs, since uploads go straight here. Upload results, the digest's rejected-run notes (`analytics/snapshots/rejects/`) and its sent-email copies (`analytics/health/digest-sent/`, old versions after 1 day) expire after 7 days. | Players' uploads live only here. Standing the stack up again needs the old bucket imported, or emptied and deleted by hand, first. |
| **CloudFront distribution** | `slay-my-stats.com`, HTTP redirects to HTTPS, default root `index.html`. Behaviors below; `auth/*` goes to the ingest Lambda's Function URL. | One domain for the site, the profile data and the sign-in, so the browser needs no CORS and the session cookie stays on the site. |
| **CloudFront Function** (`ProfileUrlRewriteFunction`) | Viewer request, JS 2.0. Sets the URI to `/index.html`. | Page URLs like `/u/<slug>` have no S3 object. Rewriting at the edge keeps the shareable URL in the address bar. Attached only to page behaviors, so asset requests never pay for it. |
| **Route 53 A record** | Alias to the distribution, in an existing hosted zone. | The domain. The hosted zone is created outside CDK. |
| **ACM certificate** | Imported by ARN, us-east-1. | CloudFront only reads certificates from us-east-1. Created outside CDK. |
| **Ingest Lambda** | Python 3.12, 256 MB, 15 s timeout, one-week log retention. Function URL with no CORS, reached through CloudFront's `auth/*`. | The Steam sign-in and its 30-day session cookie, feedback, What's new reactions, and the upload URL: it checks the session and the rate limits, then hands out a presigned POST for one upload. `POST /auth/upload-report` (signed in, same origin) takes one of four fixed reasons from an upload page that stopped by itself and writes a single `{"upload_stall": reason}` log line, at most 5 per signed-in account per 10 minutes per container; it touches no store and is not counted by the alarms. The morning digest's Health section counts those lines as an "Upload stalls" row that is never flagged. On gamma it has its own CloudFront behavior ahead of `auth/*`. No API Gateway, and it never sees the upload, so it stays small. |
| **Mod Lambda** | Python 3.12, 256 MB, 15 s timeout, one-week log retention. Same code as the ingest Lambda, answering only `/mod` and `/mod/runs`. Public Function URL, no CORS. | The game mod's door (see "Mod uploads"). Its own function so it can be shut off alone. |
| **Process Lambda** | Python 3.12, 1024 MB, 5 min timeout, one-week log retention. Invoked by S3 for each new `raw/` object, retried twice. | Parses an upload and merges it into the profile a month at a time, so it costs the same however big the profile is. A 20,000-run upload took ~50 s locally; only one that big runs long. |
| **Failure Lambda** | Python 3.12, 128 MB, 15 s timeout, one-month log retention. The process Lambda's on-failure destination; can only write `users/_uploads/*` and publish to the alert SNS topic, which has one email subscription on production and none on gamma (the test site never emails). | When an upload has failed every retry, writes a failed result so the uploader's page says so instead of waiting, logs it, and emails you the raw key and the error. Lambda calls it directly, with no queue to poll, so it costs nothing unless something fails (SNS's first 1,000 emails a month are free). |
| **Digest Lambda** + schedule | Python 3.12, 256 MB, 180 s timeout, one-month log retention. Production only. An EventBridge Scheduler cron at 8 AM America/Chicago invokes it; it can read `users/*`, `analytics/*` and `mod/v1/picks.json.gz`, write `analytics/views/*` and `analytics/health/*`, read the access-log bucket's `site/*`, read (FilterLogEvents only) the Lambda log groups of the upload, rebuild, benchmark and pick-model functions, read the kill-switch budget named by `KILL_SWITCH_BUDGET_NAME` (`budgets:ViewBudget` on that budget alone), send email through SES, publish to the alert SNS topic, write the adoption table and put metrics in the `slay-my-stats` namespace. | A daily summary of uploads, feedback, page views and page speed, reported for trends (see [Page views](#page-views)). A line near the top says whether a mod upload and a website upload have completed since the live release (`release_proof.py`): it fetches the site's public `build.json` and reads the upload results since that deploy, at most the 7 days they are kept, under its existing `users/*` and `analytics/*` read grants; if it can't, the line says so. Its Health section shows only the rows that need attention (the rest are left out; with nothing flagged it says All clear). It covers what failed quietly in the last day, the nightly benchmark job's time, restart and memory warnings (their own "Nightly stats job" rows), the kill-switch budget's spend so far and forecast, the mod's log health per version, the last profile rebuild, whether yesterday's digest ran and the pick model file's age; it flags anything to check in the email's subject and sets no alarms. Its Spirenet row (`spirenet.py`) says whether the spirenet version the mod ships is behind the newest release, from two anonymous GETs: the latest release page on `github.com` and the mod's `botnet_manifest.json` on `raw.githubusercontent.com`. The row is in the warning colour when a newer release is out, without counting toward the subject's health flag. Every line in the email that needs attention uses that one colour. Its Workshop section (`workshop.py`) makes anonymous outbound calls for the mod's Workshop item: a POST to `api.steampowered.com` `GetPublishedFileDetails` (subscribers, lifetime subscribers, unique visitors, favorites and the creator's ID), and GETs of the comments and discussions on `steamcommunity.com`, all within 20 s. It keeps what was already reported in `analytics/health/workshop.json.gz`, saved only after the email is sent; a source that cannot be read is named in the email and its state is left alone. Invoked by hand with `{"workshopDryRun": true}` it prints counts and sends and writes nothing. |
| **SES identities** | Production only. The domain, verified by DKIM records CDK adds to the hosted zone, and the alert email, verified once by a link SES sends to it (the account is in the SES sandbox, which can only send to verified addresses). | The digest goes out as HTML tables with a plain-text copy beside it. If SES refuses, the plain text goes through the alert SNS topic instead. A daily email stays well inside SES's free sends. |
| **Adoption table** `slay-my-stats-adoption` | DynamoDB, provisioned at 1 read and 1 write (inside the always-free 25), deletion protection, **retained**. Production only. One row a day, keyed by date. | The day's player, run and feedback counts, kept for trends. The digest also sends six of them, plus the day's page views and visitors, as CloudWatch metrics for the dashboard; CloudWatch keeps those 15 months, the table keeps them for good. |
| **Feedback table** `slay-my-stats-feedback` | DynamoDB, on-demand, point-in-time recovery, deletion protection, **retained**. Partition key `env` (`gamma`, `prod`), four indexes for the inbox's filters, TTL on the hourly throttle counters only. Its own stack, shared by both stages; IAM holds each Lambda to the `env` values it may read or write. | The feedback notes, their +1s, replies (`reply#`) and who follows each note (`follow#`), the FB-n counter, and the reactions on What's new posts (`react#`/`rcount#` items beside the notes, which every note query skips). One table so a note keeps its number and history wherever it is read from. |
| **SSM parameter** `/slay-my-stats/session-key` | SecureString, imported by name, production only; the ingest Lambda gets read and `kms:Decrypt`. | Signs the session cookie. Kept out of the template and the Lambda's settings, since anyone holding it could sign in as anyone. Rotating it signs everyone out. |
| **SSM parameter** `/slay-my-stats/steam-api-key` | SecureString, imported by name; the process and mod Lambdas get read and `kms:Decrypt`. | Steam Web API key for display names, and for confirming a mod's Steam ticket. CloudFormation can't create a SecureString with a real value, so it's created with the AWS CLI. |
| **Metric filter + alarm** `SiteUploadRefusals` | Production only. Counted from the ingest Lambda's `/auth/upload` log lines marked `"via": "site"` with a status of 400 or more, leaving out `cooldown` and `conflict` (a player's own double click). Alarm at 2 in an hour; notifies the alert SNS topic. Signed-out 401s are answered before the handler logs and never count. | Visitors being refused when they upload (for example every visitor sharing one edge address and hitting the per-address limit with 429 `rate_limited`), or a 5xx, emails you. One refusal is noise. |
| **Metric filters + alarms** `ModRequests`, `ModRefusals` | Production only. Counted from the mod Lambda's log lines marked `"via": "mod"`. Alarm at 30 requests in 5 minutes, or 10 refusals or failures in 15 (401, 403, 5xx, and 429 other than the mod's own cooldown); both notify the alert SNS topic. | A mod stuck sending in a loop, or someone poking at the mod path, emails you. A handful of requests a day is normal. |
| **Alarms** `LambdaErrors`, `LambdaThrottles`, `FeedbackWriteThrottles`, `FeedbackReadThrottles`, `DataBucketSize` | Production only. `LambdaErrors` counts failures logged by the prod functions (an uncaught error, a timeout, out of memory) through a metric filter on each prod function's log group into one `ProdLambdaErrors` metric, so gamma's functions never trigger it; a function that fails without logging is missed. `LambdaThrottles` watches `ProdThrottles`, the count the throttle watch (next row) logs: 1 or more in 15 minutes, and missing data counts as breaching, so it also fires when the watch stops reporting. Feedback table read and write throttles, 1 or more in 5 minutes (both sites share that table, so these two alarms are not prod-only); the data bucket past 3 GiB, checked daily. All notify the alert SNS topic. One metric per alarm, since CloudWatch bills metric-math and Metrics Insights alarms per metric: with the three log-metric alarms and the two edge alarms, ten of the 10 free. | Any function failing (sign-in, uploads, feedback, processing, the digest, the kill switch), the site being throttled, feedback not saving, or the bucket filling up emails you. |
| **Throttle watch** Lambda + schedule + metric filter | Production only. Python 3.12, 128 MB, 60 s timeout, reserved concurrency 1, no retries, one-month log retention, run by EventBridge Scheduler every 5 minutes. It asks CloudWatch for the `Throttles` of every other Lambda function in the production stack (the stack lists them for it) up to a minute ago, reading again the last 10 minutes it had examined so a datapoint that arrives late still counts (only the increase), and logs `{"prod_throttles": n, "functions": {...}}`, 0 included. The SSM parameter `/slay-my-stats/throttle-watch/watermark` holds how far it has examined and what it counted in the last 10 minutes: the watermark moves only when every query worked (a failed one is retried, and raises once it is more than 10 minutes old), and a missed run is made up (24 hours at most). The zero line is logged only after the parameter is saved. The deploy that creates the alarm puts one 0 datapoint (a custom resource), so it does not fire before the first run. `{"self_test": true}` logs a count of 1. | Lambda's `Throttles` has no stage dimension and a throttled call leaves no log, so this is how gamma stays out of the alarm. The log group named in the alarm says which function was throttled. A throttle email arrives a few minutes later than with Lambda's own metric. |
| **Dashboard** `slay-my-stats` | Production only, last two weeks by default. | Every alarm's state in both regions; players, total players, runs added and feedback filed per day (from the digest); Lambda invocations; DynamoDB capacity used by both tables; the data bucket's size and object count. |
| **Edge alarms** (`SlayMyStatsEdgeAlarmsStack`) | Its own stack in us-east-1, where CloudFront's metrics are; production's distribution only. An alarm on any 5xx in 5 minutes, and one on 20,000 requests in an hour; both notify that stack's own SNS topic, with the same email subscription. Deployed by hand: `infra\.venv\Scripts\python.exe tools/deploy.py --edge-alarms`. | The site erroring, or traffic far past anything seen so far, emails you. No 4xx alarm: a signed-out visit's `/auth/me` is a 401. |
| **Budget** `slay-my-stats-kill-switch` | A small monthly limit ($5; $3 for the test site) on actual cost, filtered to Lambda, CloudWatch and S3. Notifies SNS. | All of these stay inside the free tier at normal traffic, so spend past the limit means abuse. Route 53's fixed zone fee is left out so it can't trip it. |
| **SNS topic + kill-switch Lambda** | Python 3.12, 128 MB. Only permission: `lambda:PutFunctionConcurrency` on the ingest, mod and process functions. | Sets their reserved concurrency to 0. Budgets evaluate a few times a day, so this bounds a sustained attack rather than stopping it instantly. Undo by putting each function's cap back (`aws lambda put-function-concurrency --function-name <fn> --reserved-concurrent-executions <cap>`), not with `delete-function-concurrency`, which would drop the cost cap too. A later deploy only resets it if the cap in the template changes. Standing caps: process 10, mod 20, ingest 20, rebuild worker 60, rebuild coordinator 1. |

**Digest Health check for cost (the burst alarm)**

- **Kill-switch budget** is the digest's burst alarm. It runs first, with a few quick tries, and calls `DescribeBudget` in `us-east-1` (account id from the function's own ARN). It shows, for example, "$0.99 of $3.00 (33%), forecast $1.58 (figures lag by up to a day)", or "no forecast yet" when AWS has none (the actual is still checked). A forecast below the actual spend is left out, since AWS's forecast can lag behind it. It flags actual spend at or above 70% of the limit or a forecast at or above 80%; the flagged text is short, for example "check this - $2.57 of $3.00 (86%). At $3.00 uploads stop on prod. Undo steps: docs/architecture.md." (the limit stops uploads, mod uploads and run processing; undo steps are in the kill-switch row above, and where to look for what drove the spend is below). It also flags a failed call, a missing actual figure or an unusable limit. Billing data lags by up to a day, so the row can trail a spike, and a small request burst may not move the bill at all; it catches sustained cost, not every burst.
- The digest no longer scans the data bucket's S3 access logs (the daily sample was slow and its counts were estimates). The access logging itself, its 14-day retention and the log buckets are unchanged and still readable by hand, and the page views still read the site's logs. Old `analytics/health/s3-<day>.json.gz` records stay in place; nothing reads or shows them.

When `LambdaErrors` fires, `infra\.venv\Scripts\python.exe tools/lambda_errors.py --at <alarm time, UTC>` names the failing function and the first error per request (read-only; run it with the `sms-claude` profile).

When the morning digest's Health section flags the **Kill-switch budget** row, or its S3 requests row looks high, `infra\.venv\Scripts\python.exe tools/s3_burst_report.py --site prod [--day YYYY-MM-DD ...] [--since-first] [--full] [--yes] [--cost-explorer]` says what drove it (read-only; `sms-claude` profile). With `--cost-explorer` ($0.01 a request; off by default) it prints Cost Explorer's S3 request usage for the days (account-wide: prod and gamma share the account, and a day Cost Explorer has not filled reads "not billed yet"), then for each day, from the data bucket's server access logs, the requests by operation, the 404/403/other split, the top requesters (roles and services, no addresses), the top key prefixes (ids and slugs collapsed), the busiest hours and the estimated dollars per operation class, then a "What stands out" block that keeps what was observed apart from a possible cause. The logs expire after 14 days (an older day reads "no logs", never zero) and a day is about 29,000 tiny files, so by default it reads at most 1,500 (every file over 3x the median size in full, the rest a seeded sample by hour, scaled by bytes; figures read "about N"); `--full` reads all. It prints its own estimated request cost first and needs `--yes` above $0.05. With that flag, a day's log GET and PUT/LIST totals are checked against Cost Explorer's quantity, with a WARNING past 25% apart; logs below the bill is expected, since they cover the data bucket only. Log files come through the local S3 cache (`tools/s3_cache.py`).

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

A month download can start and then stop sending, so the page races a backup request for a month that has gone
silent, and the first complete file wins. The silence allowed before a backup is 15 s while nothing has arrived and
4 s once something has. The page shows its error after 60 s of silence if nothing has arrived, else after 30 s.
A month the summary lists can be missing for a few seconds (it is deleted before the summary is rewritten), so the page
then waits 2 s, reads the summary again and loads what it now lists, at most twice, before showing the error.

### Stored data

| Key | Served | Contents |
|-----|--------|----------|
| `users/<slug>.json.gz` | yes | profile summary: `{"v":2, "name", "parser", "months": {"YYYY-MM": [start times]}, "noRaw"}` |
| `users/<slug>/<YYYY-MM>.json.gz` | yes | that month's parsed runs: `{"v":2, "runs"}` |
| `users/<slug>/_seeds.json.gz` | yes | each run's seed, result and the cards and relics it offered (plus cards an event or Ancient put straight in the deck), compact, for the Seeds page's All players toggle |
| `users/_index.json.gz` | yes | every player's slug, name, run count and last upload, plus the totals the Players page shows (wins, A10 wins, Dread wins, newest run, best ascension and Dread win per character), for the home page's recent uploads and the Players page |
| `users/_stats.json.gz` | yes | site-wide running totals for the home page (see below) |
| `users/_stats_acts.json.gz` | yes | the card and relic pick tallies split by act, kept apart so the home page does not fetch them |
| `users/_showcase.json.gz` | yes | the home page's "Standout wins from the last 30 days", rebuilt nightly from the last 30 days of wins: Standard and Dread at the top level, Daily, Blitz and Custom each under `other`, each capped on its own (`showcase.py`) |
| `users/_hall.json.gz` | yes | the Hall of Fame page's records, rebuilt nightly from every published run: the top 10 per record, every flawless final boss win and the players with an A10 win on every character. Standard and Dread wins only, no custom-run modifiers or auto-play mod (`hall.py`) |
| `users/_uploads/<id>.json.gz` | yes | one upload's result (counts, or why it failed), which the page that sent it polls. The id is random; expires after 7 days. |
| `users/<slug>/_coop.json.gz` | yes | the profile's co-op runs that other profiles have a copy of: `{"v":1, "runs": {"<ts>": {"i", "with": [{"slug", "ts", "i"}]}}}`, `i` being the party slot (see [Co-op links](#co-op-links)) |
| `mod/v1/pack.json.gz` | yes, at `/mod/` | the mod's daily stats snapshot: fight lines, card and relic win and pick totals and event choice totals; kept an hour |
| `cache/pick-models/<built>.json.gz` | no | a private copy of each published pick model, so a suggestion the mod recorded (with that `built`) can be re-scored with the exact model |
| `mod/v1/pack.meta.json.gz` | yes, at `/mod/` | `{"built", "id"}` of the snapshot above (both already in it), so the ingest can check an uploaded run's snapshot without downloading the pack |
| `analytics/health/digest-sent/<weekday>.json.gz` | no | a private copy of the morning digest email as sent (transport, subject, text, and the HTML when SES took it), one slot per America/Chicago weekday (0 is Monday), written by the digest after it sends; read with `tools/read_digest.py`. It holds player names and feedback comments and lasts about 8 to 9 days, no guaranteed maximum (it expires after 7 days, and an old version 1 day after that). Deleting a profile or a comment does not remove it from earlier copies |
| `analytics/snapshots/<upload id>.json.gz` | no | per mod upload, which snapshot its runs were rated on; reported for trends. The digest's alert (subject, banner, first text line) covers only the newest published mod version (`version` in the mod's `SlayMyStats.json` on `raw.githubusercontent.com`, fetched only when there is trouble), or every version when that can't be read (the alert line then says so); its listed cases put the alerting version first |
| `analytics/snapshots/rejects/<upload id>.json.gz` | no | per upload that rejected runs, up to 10 distinct runs with why, where, the rejected value, the disallowed symbols and the mod (each at most 80 characters), for the morning digest. Kept apart from the upload result, which the uploader's browser reads; expires after 7 days |
| `mod/v1/synergy.<hash>.json` | yes, at `/mod/` | the synergy tables the snapshot names; named by content, kept a year |
| `mod/v1/advice.<hash>.json` | yes, at `/mod/` | the mod's card-suggestion data the snapshot names (`mod_advice.json` at the repo root); named by content, kept a year, never deleted |
| `mod/v1/picks.json.gz` | yes, at `/mod/` | the mod's pick model: decision trees trained daily on winning OP, Hype and Mid runs' card rewards; kept an hour |
| `cache/pick-screens.json.gz` | no | those runs' reward screens (deck, offer, what was taken), handed from the benchmark to the pick model Lambda |
| `ids/<steamid>.json.gz` | no | `{"slug"}`, so an upload finds its profile |
| `coop/<seed>.json.gz` | no | every uploaded copy of a co-op game on that seed whose uploader shared the party's Steam IDs: `{"slug", "ts", "party", "i", "ids"}` |
| `raw/<steamid>/<time>-<id>.ndjson.gz` | no | every upload exactly as sent, so profiles can be rebuilt after a parser fix |
| `limits/` | no | when upload URLs were last handed out, per Steam account and per IP address |
| `analytics/views/<day>.json.gz` | no | one day's page views and page speed reports (see [Page views](#page-views)): views by page, player-page tab, player and run, visitors, page loads by source, and compact report rows with no address, user agent or time of day. |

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
| Upload URLs | 5 per IP address (per /64 for IPv6) per hour, and 60 seconds apart per Steam account. On gamma the release check's test account skips the per-address limit |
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

The same key can carry `help`: one entry for each card pick, shop, grid (remove, upgrade, transform) or map move the mod made a suggestion call for (`{"kind": "card", "shop", "grid" or "map", "floor", "options", ...}`, plus `act` on a map move). A card, shop or grid entry has `asked`: true when the player clicked the question mark on that screen, false when the mod only logged what it would have said (a missing `asked`, from older mods, means true; the parser keeps it on every such entry). A run whose raw card, shop or grid entries carry an explicit `asked` (the mod logged every draft screen when it opened, not only the clicked ones) gets `helpEvery: true`; the Overview's drafting-help chart counts those runs only, since on an older mod's run the default `asked: true` is not a click. It may also carry `call` (the model's suggestion: `pick`, an index into `options` or -1 for Skip, and `bars` 1 to 3), drawn as confidence bars after the suggested option, and `askedDiffers` (object) and `error` (string), kept and not shown. A card-like `options` entry is a card id, or `{"id", "upgrade", "mark"}` with `mark` green, yellow (a soft recommendation) or red (said not to); `skip: true` is a suggestion to skip. A map move lists `[row, col]` options, the next node of each shown route (`elites`, `safe`), the way to the nearest shop (`shop`) and the elites it warned about (`warned`). The parser keeps the marks as sent, and adds what was taken (from the run file where it can be joined, else the mod's own `taken`, kept as `modTaken`), `tookMarks`, `tookRed` and `followed` when something was recommended and the choice is known. The mod logs a shop again after each purchase, and one shop visit is all the shop entries of one floor, also with other screens logged between them (`run._merge_shop_repeats`). Each entry the player asked on is a screen of its own, and the page never folds shop entries together. An entry not asked on is folded into the nearest asked one before it (else after it), which lists its purchases, and a visit never asked on is one screen. An asked screen is judged only on the purchases logged on its own entry; a never-asked visit is judged by its first entry's call against all its purchases. A screen of another kind that folding leaves next to a different one is marked `apart`, so the page does not fold it into that one. A shop entry's `asks` (the purchase count at each showing press) is kept and not yet counted. The run's page lists them under **Suggestions** (open on desktop, closed on a phone), each option drawn in its mark's colour, with a small table at the top (rows Asked, Not asked, Not recorded and Total; columns Screens and Followed, an "x of y" for asked and not asked screens, "–" where there is none), and "N asked" beside the title when the panel is closed; screens the player did not ask about are listed too, muted with dashed edges, and counted apart. The counts and `followed` tallies cover asked screens only. A `map_pick` entry is told by `clicks` (the mod's count of button clicks on that screen): above 0 asked, 0 not asked, absent (an older build that set `asked` when the screen opened) not recorded, which is counted as neither (its own Not recorded row; the Overview chart keeps the run's dot but leaves it out of the average); a `map_pick` with clicks and a legacy `map` entry on one floor count once (`helpState`, `helpDedupe` in `js/run-help.js`). It is a count of help asked for, not a score. The parser keeps every field the mod writes, as sent and whatever the kind (`run.HELP_LOG_FIELDS` lists them; `HelpLog.cs` in the mod repo is the source): the screens of kind `ancient` (the Neow or Ancient relic choice: `encounter`, `suggestion`, `weight`, `weights`, `bars`, `source`, `taken`, ...), a shop's or grid's `values` (the model's chance and 0-2 bars per option), every `call` field (`path`, `model_pick`, `model_bars`, `barred`, `rule`, `trigger`, ...), and a map's `hp`, `maxHp`, `band` and `eliteChecks`. A call with `src` ("bot" or "ours") is the pick that was shown and by whom: it has no `bars`, may carry `ours` (our own call when the bot's was shown) and `bot` (`kind`, `id`, `slot`, `net`, `ms`), and the parser adds `followedCall` (the taken item is the shown pick, Skip counts) to it on every kind, asked or not; the page shows that verdict and the shown pick as a suggested pick (the source is kept in the data, never drawn), and the same verdict on the floor's tile of the Timeline. The kinds `event`, `map_pick`, `rest`, `reward`, `treasure` and `card_select` (an out-of-combat card selection: `select`, `source`, `options`, `taken`; `options` is only the first cards of the deck grid, so the panel draws the screen's name and the taken cards, never the option list) are kept whole like `ancient`; `bot` and `ours` sit at the entry's top level; a shop entry's `taken` lists every purchase (cards, relics, potions, `CARD_REMOVAL`) and its call is followed when the pick (or, at -1, the bot's `id`: the removal, a relic or a potion; otherwise leaving) is among them, and differences between the mod's list and the run file are logged as `run.help mod and run file differ` warnings (`run.help_disagreements`; a relic that hands things over when picked up is allowed for), apart from the `run.help invariant broken` errors, which are parser faults only. The mod's top-level `bot_health` counts are kept as the run's `botHealth`. Strings in an upload may hold only A-Z a-z 0-9 _ . - (a map node is sent as `x_y`, not `x,y`). The Suggestions panel draws card, shop, grid, map, ancient and those kinds; the rest is the owner's study data, read from the run database (`advice_asked`, and `advice_ancient` for the relic screens; a field with no column of its own lands in their `extra` column). A call the parser cannot read is kept as `callRaw`. Tests run real raw uploads (`infra/tests/fixtures/help_log`) through ingest and the database, and fail when `HelpLog.cs` writes a field the parser or the database does not know. The released mod does not send `help` yet.

It can also carry `chests`, at most 40 entries, one per award of a multiplayer relic chest: the floor, the relics on the shelf, each seat's vote (-1 skipped), which seat got each relic and every rock paper scissors roll with its throws (seats are places in the run's player list, no ids or names; the format is at the top of `relic_rolls.py`). Ingest keeps an entry only when all of it holds, the throws replayed by the game's rule included, drops the rest with a logged reason, and puts the kept ones on a multiplayer run as `relicRolls` (absent when the list was not sent or nothing in it was kept: the mod sends none when it has no chests). The Partners team page counts won and lost rolls from it, and `tools/check_published.py --rule relic_rolls` compares it with the run file.

The same key carries `logHealth` from mod v0.0.19: the recorder's own account of the event log (`v` 1; `events`, `fightsStarted`, `fightsEnded`, `lastFloor`, `skippedWhilePaused`; `incompleteFights`, the 0-based indexes of fights left open, counted by `fight0` in log order with abandoned attempts included; `hookFailures` by hook with `n`, `firstSeq`, `lastSeq`, `firstFloor` and a `first` message; `ignoredPreview` counts of ignored event kinds; `recorderFatal`; `truncated`). The parser keeps it as the run's `logHealth`, reduced to those keys: counts are whole numbers up to 10^9, at most 50 fight indexes and 32 hooks or kinds, and text is cut to 80 characters with anything outside A-Z a-z 0-9 _ . - turned into `_`, because the upload check refuses other characters; anything malformed is left out and never fails the run (`run._log_health`). An older mod sends none. Inside an affected fight the log also holds `err` events (`hook`, `type`, `msg`), kept like any event with bounded values. A fight whose log cannot be trusted gets no `measured` row (`measured.withheld_fights`, one rule in one place): one `incompleteFights` lists, one holding an `err` event, and one that ends without `fight1` unless it is the last fight of the log and the run has no later combat floor (a player who dies or abandons mid-fight legitimately ends in an open fight). The run then carries `logCut: {"floor", "reason"}` ("incomplete", "err" or "open"; the first affected floor), the run page shows a dash for each act with no readings and a note about the floors with no turn stats (floors in `logUnsettled` don't count): "Mod issue encountered: turn stats start at floor N." under the act holding the first floor with stats when the log starts late, "Mod issue encountered: some floors have no turn stats." under the first act with a gap before stats resume, else "Mod issue encountered: turn stats stop at floor N." under the act where they stop (a multiplayer run draws none of these), so a run's missing turn stats can be told from a log the mod lost. Where the log holds more fights for one floor than the run file (finished ones, or an open last one), the one whose turn count (the file writer's turns) is the run file's `turns_taken` is read; if that cannot decide, or one of them holds an `err` event, the floor gets no row, sets no `logCut` and is listed in the run's `logUnsettled`. Run records leave out the other attempts, and treat an undecided floor's like an unsettled fight. A solo fight whose undone turns cannot be settled gets a row holding only the figures every possible version agrees on, or no row, with its floor in the run's `logUnsettled` (no `logCut`). A solo row whose log misses damage the run file counts has no `arrived` (see `docs/game-data.md`). `python tools/log_health_report.py --site prod|gamma --days N` counts all of this from the recent raw uploads, by mod version, with no Steam ID or name in its output (`AWS_PROFILE=sms-claude`; read-only; uploads come through the local S3 cache, so a repeat run downloads only new ones; `--json`, `--show-runs` for start times).

A Custom Run (the game's `game_mode` of `custom`) carries `modifiers`, the ids of its rule changes (Sealed Deck, Hoarder, ...), kept as plain ids. Its header shows a gold "Custom" tag listing them on hover, and the shared filter bar's Modes checkboxes (Standard, Daily, Blitz, Dread, Custom) have a Custom box, unticked by default like Blitz; a box shows only once you have a run in that mode, and the Players buttons (All / Solo / Multi) split by party size. Saved filters from before the split map onto the new pair. Dread is on by default beside Standard, and a Dread run shows the game's Dread gem in the run list's Asc column in place of "A10", and the run header spells it out with a Dread tag instead. In the Ascension filter and the per-ascension tables Dread is its own rung after A10 (the gem beside its checkbox), so A10 no longer includes Dread runs. Custom runs stay on their own page of the run list and out of every site-wide pool (the home-page totals and the fight-demand cuts), since their rules make them poor comparisons to normal games.

The same key can carry `shops` (mod v0.0.23 and later; format in the mod repo's `docs/shop-log.md`): for each shop floor and player, the shelf with the prices shown, the gold, and each purchase in order. It stays in the `raw/` object like the rest of the upload, under the same size cap. `run.py` reads an entry instead of replaying prices when it has no `gap`, adds up, and agrees with the run file (a shop floor, the gold, the purchases and what was left on the shelf); see `shop_balance.logged_visits`. A card or relic left is then skipped when the player held its price between purchases while it was on the shelf, and void "gold" when not. Other entries are ignored and the replay covers that shop. A run with such entries gets `shopLog` (`used`, `fallback`), and `tools/check_published.py` (`shop_log`) compares the logged prices with the replayed ones and the published rows with the log.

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

### Runs from auto-play games

A run from a game where an auto-play mod was loaded says nothing about how a person plays. It stays on the
player's own profile (month files and the owner's pages are unchanged) and is left out of everything else:
the site-wide stats, the seed lists, the Players page figures (the run count shown is the runs counted; a
player with none is not listed, though their profile still loads by link), the fight benchmark, showcase, OP runs, pick screens
and the mod pack, and the co-op links of that player's own copy (a partner's own copy of the same game is
unaffected). The mods are one list, `run.ASSISTED_MOD_IDS`, matched by id without regard to case; add only verified
ones. Only the mod's own upload carries a mod list, so a later hand-uploaded copy of the same run keeps the
flag (`merge_runs` writes `assisted`; `run.run_is_assisted` is the one reader). It applies to past runs through
a recount (`OFFERS_VERSION` makes the deploy run one; no parser bump), and `tools/run_db.py` marks them with
`runs.assisted` and leaves them out of `solo_standard`.

### Runs naming content the game doesn't have

A second check (`modded.py`) reads every ID a run file names, wherever it is: every player's deck, relics and
potions, everything offered, bought or removed, encounters, monsters, modifiers, acts, enchantments and
afflictions. The mod's own `slay_my_stats_*` report is not read, and `NONE` and `DEPRECATED` placeholders pass. An ID
is real when it is in the known list below or in `run_ids.json`, a second table bundled with the Lambda
(`tools/build_run_ids.py`: the game source's IDs in `game_ids.json`, from `tools/extract_game_ids.py`, the game data files,
every build snapshot, `tools/retired_ids.json` and `tools/unsettled_ids.json`, IDs not shown to be a mod's). The
bundle build fails when a kind is missing or the extraction is older than the newest snapshot. If the table is missing
or unreadable while running, nothing is flagged and a `run_ids_failed` line is logged. As with held runs, a build with
no game data and no gameplay mod holds nothing ("no coverage"). Ancient options that are not relics (Blitz, Neow's
modifier options, Orobas's locked option) are not read as relic offers.
Known gap: a card named only in the mod's combat event log (`telemetry.log[].a.card`) is not caught, because catching
it would take a new read of the log (the nightly benchmark does not read a lost run's log).

A run only this check catches is held, like the runs below: not on the profile, in no figure or link, kept in `raw/`.
The IDs go in the summary's `built.offgame` (and `built.held`), written by every upload that holds something, also one
that adds no run. A deploy that changes the known list rebuilds the profiles it affects. A change to `run_ids.json` alone makes a
deploy rebuild nothing: runs held for an ID added there are published by a scoped rebuild run by hand
(`tools/rebuild_profiles.py --scoped`) or by a later deploy that rebuilds for another reason (`tools/patch_runs.py`
cannot add a run). A record already published stays published, as with any held run. `check_published.py`'s
`modded_content` rule, in the daily data check, fails on a counted run with an ID in neither table. `python
tools/modded_ids_dry_run.py <site copy> --out <folder>` lists those runs (`patch-list.json`).

Release step, once: after the first ship, take the published runs on that list down with the separate patch tool
(a rebuild then keeps them held). The daily data check stays red until then.

### Held runs

A reference for investigated missing IDs is kept in [tools/held-run-sources.md](../tools/held-run-sources.md).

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
(`DERIVATION_VERSION`, bumped when `derive_telemetry.py`, `fight_hp.py`, `kept.py`, `measured.py` or `records.py` change what a run publishes; a test
pins their text) or the accepted ID
list changed, the deploy runs `tools/rebuild_profiles.py --all` and `tools/rebuild_stats.py`; a changed log reading also
runs `tools/rebuild_profiles.py --measured --all` first, which lists each player's stored logs once, re-reads those logs and replaces (or removes) each
run's per-floor numbers and records. Where that pass would lose a floor a run publishes, the fuller log
in the player's original upload is stored first (`restored`; `raw/` is only read). A floor still lost is removed only if its last
attempt was abandoned; otherwise its row stays (`kept`, listed, not a failure), with the published records unless another floor
of the run was removed. `--backup-dir <folder>` (the deploy passes `local_data/rebuild-backups/<stage>-derivation<N>-<sha7>`) saves every month
file and log the pass replaces, under its key, and `tools/measured_diff.py <backup> <data folder or s3://bucket>` lists what
changed; `<key>` in the folder is what was there before the first write, and `<key>.<hash>` is other contents a later
try replaced (an upload landed in between). Copying the `*.json.gz` files back over the data restores it (only while nothing has
been written since). To undo a reading
otherwise, ship the old reading under a new, higher version; the Hall of Fame,
the OP runs file and the rating cutoffs follow at the next nightly benchmark run. Each stage records
its own last successful rebuild in its private data bucket. The first deploy without a record rebuilds once.
A failed rebuild leaves the previous record in place so the next deploy can retry. Runs that the updated list
accepts become visible, including when a player had no profile because every run was held.

The morning digest lists the held IDs no mod accounts for, in full, and names the mods in one line
(`known_mods.py`). Many mod IDs carry the mod's name before a `-` (`CARD.<MOD>-<NAME>`; a game ID never holds
one). An ID without one counts as a mod's when its run is on a build with a game-data snapshot and is shown to be
modded (a gameplay mod, an ID with `-`, or a modifier the game doesn't have): `HextechRunes` if the run shows that
mod or its modifier, otherwise `other mods`. On a build newer than our data it is always listed. The upload result carries `heldOther` (at most 100 IDs), `heldMods` (at most 50 names)
and `heldByModsOnly` (runs held for mod content only), with `heldOtherMore` or `heldModsMore` when a list was cut.
This changes only what the email says, not which runs are held.

For rejected runs the email gives each player the mod and, in words, the place in the run and what was wrong,
naming any disallowed symbol (`rejects.py`). It shows the raw value only when there is no readable name, never
a field path, and counts a run sent twice once. Writing that detail is best effort and never changes an upload's
outcome.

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
offer went on to win, for the "All" columns of the card and relic pick rate tables. Each id is ten numbers: obtained,
wins, bought, wins of bought, offers, wins when skipped, obtained without a recorded choice ("granted"), wins of granted,
shop offers, wins of shop offers not picked (`handler.PICK_SLOTS`). A shop row is a `shop` row that is neither `reward`
nor `granted`; the Cards page's Rewards view is the total minus the shop, and its Shops view the shop's share
(`shopVersion` says the last two numbers are complete, under the same rule as `givenVersion` below; relics carry them
and nothing reads them). Picks from an offer are obtained minus granted; a "void" row (a shop card or relic the player could not
afford or whose price is not known closely enough to tell, or a multiplayer chest vote for a relic not got) is counted nowhere. A shop card counts as
offered only when the player could have bought it: `run.py` picks the shelf out of the shop's card list by the slot
pattern (with `card_shop.json`, shipped beside it) and marks an unaffordable card, or one it cannot judge, "void" the
same way. Without the mod's shop log, a Lord's Parasol shop (nothing was for sale), a visit whose gold does not add up
or is less than the relics held pay, and another mod's relic get no verdict (`price_unknown`), and the whole-visit
searches of one run share one work budget (`shop_balance.MAX_RUN_WORK`). A run file written on another player's PC books a purchase as a picked row with the gold in `gold_lost`.
It counts as a buy when the run is not modded, nothing else on the floor hands out cards and that gold covers the lowest
price of what was taken (`shop_prices_seed.lost_gold_buys`). A card reward screen opened in a shop (Orrery) is marked `reward`: offered and picked count, a buy does not.
Free copies (Dolly's Mirror, Bing Bong, Hoarder) are in `eventCardsGained` only. A shop relic
left on the shelf is judged against the price it was asked at, taken from the mod's shop log where there is one (see [Mod uploads](#mod-uploads)) and otherwise replayed from the run's seed by `shop_prices_seed.py`
(shipped beside `run.py` in the ingest Lambda); where a shop cannot be replayed, against the lowest and highest price
the relic can be asked at. The file's `pickSlots` stays 7, the layout open tabs check for (a
file counted before offers were kept has none, and the page then leaves those columns out until
`tools/rebuild_stats.py` recounts it), and `givenVersion` says the eighth number is complete: only a total counted from
empty has it, and without it the Relics page reads a dash for All players' Win % picked. `_stats_acts.json.gz` carries its
own `givenVersion` under the same rule, which the page reads with an act picked. The mod's snapshot counts picks and wins
picked from offers only; while its total has no `givenVersion`, wins picked still includes granted wins. The same file holds each event's visits and options taken (`picks[char].events`, with
`eventsVersion`), for the Events page's All players column, hidden until a recount.
An Ancient node a profile lists as only the relic taken (profiles from before parser v8, whose runs have no raw copy) is
left out of those offer, pick and skip counts, on the site and in the player's own table (the relic still counts as obtained,
as granted): counted as an offer, it would read as a pick every time and a skip never. Changing that rule bumps `OFFERS_VERSION`, which makes the next deploy recount.
A relic obtained without a recorded choice (an elite or solo chest relic, a Capsule's contents, Touch of Orobas' upgraded
starter relic) is marked `granted`, counted as obtained but never as offered or skipped (for Touch's upgrade
`run.ancient_handed_over` is the one rule, with `ancientHandedOver` in `js/data.js` as its page twin for profiles parsed
before parser v19; `countedRelicRows` there is the page twin of the tallies' row rules). The seed files carry the granted and
void flags.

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
section to its email: one line with yesterday's views, the week's, visitors and page loads. The counts by page, tab, player, run and source
stay in the day file. The paths and tab names come from the requests themselves, so a new page in
`site/pages/` or a new tab in `PAGES` is counted from the day it ships; anything that doesn't look like a path or
a name is dropped. No addresses or user agents are kept, and the owner's own visits count like anyone's.

It costs nothing beyond what was already running: the pings are cached at the edge and the logs were already kept.
The day's total views and visitors also go to CloudWatch as two metrics (eight of the free ten) and show on the
dashboard's **Page views and visitors** graph; the per-page and per-tab counts stay in the files. The numbers are a day old, and standard logs are best-effort, so a few requests
can be missing. `tools/visit_sources.py` reads the same logs by hand, for page-load sources over a longer span.
Requests from crawlers and automated (headless) browsers are left out of all of it. A browser under automation (`navigator.webdriver`) sends no `/seen.txt`. If its user agent looks ordinary (Playwright's WebKit), its page load is still counted.

One day's read stops after 25 MB of gzipped log, 4,000 files or 60 seconds (`VIEWS_MAX_*` in `handler.py`),
and the email then names that day as partial, and why, for as long as it is in a section's window. A file that
would pass the size limit is not fetched, and the listing stops once it is past the file limit.

**Page speed.** The site also asks for `/perf.txt` to report how long a page took to be shown, how slow taps
were and which errors it hit. A run page also reports when its summary was painted and when its last section was
drawn, the time spent in the section code and in layout, how long it waited for the party members' copies of a
multiplayer run, and whether it was a return to a run already drawn. On the default multiplayer view the summary is
drawn from those copies, so "Summary shown" includes that wait. A run drawn twice in one view (sorted while it was
still drawing, say) reports no section figures. A page
opened in the background or prerendered sends one `hidden` report and its load is not timed. Each report is numbered
within its page load. A page opened with `?test=a`, `b` or `c` marks its reports for that page load (`b` draws no
shadows, `c` draws a run without maps and floor charts); the digest tables those apart and leaves them out of its
other page speed figures. Page views still count them. `infra/lambda/ingest/speed.py` reads those from the same pass over the same rows. It
takes only the listed fields, each from a fixed list or pattern, so a request with anything else is left out whole
(the count of those is kept in the day file and written to the digest's log). At most 5,000 reports a day and 500
from one address are kept (marked test reports have that cap to themselves); the address is only used for that cap
and to count once a report that arrives twice within 10 seconds (background openings and errors excepted). The user agent is not kept, only a short device and browser name read from it (such as iPhone Safari). A report still counts when the visitor
closed the connection before the reply (status `000` in the log). The **Page speed** section follows Page views,
never in the subject. It is one table, the same in the HTML and the plain text (`speed.short_table`): the typical
(median) time and the visits, on phones and on computers, for runs won with all three acts (from a link and switching
to), then Overview, Cards, Relics, Events, Hall of Fame and OP runs (first load or moving to it, whichever had more
visits, named in the row). No figure is hidden for few visits. A run is marked three-act by the report's `fa=1`, so
those rows count only reports made since the site began sending it. Under the table (`speed.short_lines`): any page
that got at least 25% and 0.5 s slower than the week before (5 visits in both weeks); any typical time over 2.5 s
from 5 visits; and error reports, failed loads, partial reads and reports dropped by the limit. The week before is why it
reads 13 earlier day files where Page views needs 6. The full tables are not in the email: the digest function logs
them under a `page_speed_full` line, so search its log for that and read on from there. Their percentiles are nearest-rank (a value someone
actually reported), and a page with under 20 visits shows its longest time in place of the slowest quarter. If it
fails, the digest logs `speed_failed` and sends the rest. `tools/speed_section.py <log folder> <day>... --out
<file.html>` prints the full tables and writes the email's short section from downloaded logs.

### Maintenance tools

`python tools/rebuild.py --env prod` rebuilds every profile and recounts the stats in AWS, in the rebuild
Lambda. A second pass only refreshes every player's multiplayer links (nothing is re-parsed): the links of games with
ambiguous copies use the clock gaps learned from the games the first pass linked (`--passes 1` skips it) (55 players at a time, 5 under the rebuild worker's own cap of 60 so no call is turned away, and uploads keep theirs; the stats recount is also split across the workers, one player each, and merged in the coordinator; it prints the five slowest players with their per-step timings); `--steam-id <id>` limits it
to one player, `--stats-only` skips the rebuild, `--dry-run` writes nothing. It runs the code deployed on that stage.
The tools below are the offline fallback: they work on `local_data/` (the dev server's store), or on the live bucket
with `--bucket slay-my-stats-data` (needs AWS credentials). Each has `--dry-run`.

- `tools/rebuild_profiles.py` re-parses players' kept uploads after a fix to `run.py`'s parser. Bump
  `run.PARSER_VERSION` with the fix, then `--stale` rebuilds the profiles an older parser built. `--all`
  rebuilds every profile, and brings in held runs the game data now knows (see "Held runs").
  `--scoped` is what the deploy runs: it rebuilds only the profiles the change can affect (a profile's build stamp,
  `PARSER_SCOPES` and the known-ID diff in `tools/rebuild_scope.py`), advances the rest without re-parsing, and rebuilds
  whatever it cannot vouch for. Declare a scope there whenever you bump `PARSER_VERSION`; no entry rebuilds everyone.
- `records.damageInTurn` counts everything the player caused in one turn: own and pet hits (HP + Block + overkill) and
  the HP removed by damage no dealer is named for (Poison, Doom, Demise and the like; in multiplayer, this player's share
  by `fight_hp.owners()`, rounded once per turn). `parts` (`own`, `pet`, `doom`, `poison`, `other`, nonzero only) adds up
  to `n`. Damage in the enemies' turn end belongs to the turn that just ended. If damage nobody can be named for could
  change the best turn or its size, there is no record.
- Damage in `measured` and `records` is only what the players dealt to living enemies. `tools/power_curve/fight_hp.py` gives
  every enemy HP loss and hit a cause and every reader uses it: allies, hits on a dead body whose HP the game set to a
  billion, minions leaving with their leader, a bomb blowing itself up and Fur Coat setting HP to 1 are left out. A loss
  nothing explains still counts. A multiplayer log with no player seats on its events gets no turn records.
  Only creatures with the Minion power (or Fabricator bots) count as leaving with their leader.
- The co-op split (`damageBySlot`) also credits damage the game names no dealer for (poison, Demise, Haunt, Strangle,
  Doom, Judgement, a hit the log missed) to the player whose stack or card dealt it, shared by each player's part of a
  stack. What the log can't prove is credited to nobody. The Poison that Concoct adds goes in the Concoct player's
  share, not the attacker's, where the log proves it was Concoct's (otherwise the attacker's).
- Turns a player took back with an undo mod are left out of a solo run. The log holds both the undone plays and the
  replacement, so `tools/power_curve/kept.py` follows the player's energy, card piles, HP and turn numbers and, where an
  event contradicts them, searches for the history with the fewest undos that explains the rest of the fight. A rewrite
  is published only when it is certain: the histories left have the run file's number of turns, none gains more block
  than the game's end-of-turn snapshot shows, and all of them publish the same figures. A fight with a recorder gap (an
  `err` event, or listed incomplete by the mod's `logHealth`) is never rewritten. `measured`, `records` and the showcase
  tiles read that one final version, and its turns count like any other. A fight that can't be settled keeps its HP
  figures, leaves out energy, cards played, draw and junk (the page shows no figure), gives no turn record, largest hit
  or most overkill, and leaves the run's Block or overkill total empty if the fight could overstate it. A turn record,
  largest hit or most overkill is published only when no such fight could beat it: when any of its turns or hits, as
  logged with the undone plays included, is higher than the best settled one, the record is left out (a tie keeps it).
  In a multiplayer run a taken-back turn counts once and gives no turn records.
- Known gap: if the mod fails to log an energy gain in a fight's last turn and writes no `err` event, the log can look
  like it holds an undo.
- Turn records (`records.py`) go by each player's own turn number, not the log's one `t`: an extra turn advances only
  that player, a block gained between two fights belongs to turn 1 of the next, and energy counts only when gained
  inside an open turn (also for the energy gained per fight in `measured`). A turn number going back, or energy coming
  back with no gain logged, marks a taken-back turn. A card paid for with no logged play counts as one played by hand.
- `tools/rebuild_profiles.py --measured` writes `measured` (per-floor energy and cards, for the Keeping Up chart)
  onto runs uploaded before the Lambda worked it out, from their stored event logs, without re-parsing the runs. It,
  or a parser bump that rebuilds every profile, which recomputes them from the raw uploads, is how they are
  re-derived after the reading changes (it also re-reads each run's `records`, and removes
  `measured` and `records` a log no longer gives). In a co-op fight with support recorded, each row also
  carries `turnPeakBySlot` (per directed pair, the most damage and block one player added for another within one turn,
  with that turn) and `cardsGivenBySlot` (cards a seat
  generated into or handed to another seat, each card once); a turn is the number the `turn0` events carry. Old
  logs have none of these keys. A full rebuild (`tools/rebuild.py`) re-reads each raw upload's own log. Copies of one
  run are combined as uploads combine them (below). Where the latest copy's log is shorter than an earlier one's and
  that earlier copy is the same play, the latest copy is first read from the stored log, which is the fullest, and then
  does not count as a shorter log. Runs
  with no raw copy need `--measured --all` to pick them up from the stored telemetry.
- A run sent again (`handler.combine`, used by uploads and rebuilds) takes the newer copy, except that a poorer copy
  removes nothing. An older snapshot of the run changes nothing. Where both copies played the same floors the same
  way, a copy with no log, or a shorter log than one seen before, keeps the log figures already there (adding those of
  floors only it reaches), and help, maps and mods list what either copy has. Copies that went different ways, or that
  are equally long with a different result, carry nothing over. A multiplayer link is taken only from a copy with the
  kept record's floor and result. The daily check (`copies_kept` in `tools/check_published.py`) fails a published run
  that lacks what an uploaded copy gives.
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
