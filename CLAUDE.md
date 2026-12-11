# Project notes

## Docs move with the change

When a change works, update what it touches before calling it done: the README,
the architecture diagram (`docs/slay-my-stats-architecture.drawio`, then re-export
`images/aws-architecture.png`), docstrings and comments. `python tools/check_docs.py`
catches the AWS part (a resource missing from the diagram, or drawn but gone); the
pre-commit hook runs it whenever infra, docs or the README are in a commit.

## Styling: the type scale and the shared controls

Font sizes are `var(--fs-*)` tokens (xs 14px is the floor), segmented choices reuse
`.roster-seg`, tabs/pagers/toggles are `.pill`. The rules and which level is for
what are in [AGENTS.md](AGENTS.md#styling); `python tools/check_styles.py` enforces
the sizes and the pre-commit hook runs it when CSS, JS or `run.py` are in a commit.

## What's new copy comes from the owner

The What's new page intro and every post in `site/whats-new/` are the owner's words, not ours.
Draft one when asked and suggest edits to theirs. Trimming, organizing and tightening are fine,
but keep their voice: don't swap in different phrasing or tone, and never add claims, features or
detail they didn't write. Show the exact before and after in the message that asks for approval,
as for any public text.

Open: a way to suggest flagship changes worth a post (so the owner can pick what to write up).
Not built; ask before inventing one.

## Public copy: no em dashes, no AI-isms

Prose a reader sees (site pages, What's new posts, the README, mod strings) should read like the
owner wrote it. Cut these:

- Em dashes in prose. Use a full stop, comma, colon or parentheses. A `—` used as a separator in a
  page title or date range is fine.
- "not just X, it's Y", "it isn't X, it's Y", "less about X, more about Y".
- Filler transitions: "That said", "Worth noting", "Here's the thing", "The good news is",
  "Let's be honest", "At the end of the day".
- Weightless modifiers: seamlessly, effortlessly, robust, powerful, quietly, genuinely, deeply,
  unlock, elevate, delve, leverage.
- Rhetorical closers ("So whether you're ... or ..., ...") and three-item lists where the third
  item is there for rhythm rather than information.
- Explaining a joke or an aside ("which is handy when ...", "which is nice if ...").
- Abstract framing where a plain noun works: "where the focus sits", "the difference is the
  approach", "this is where X comes in".

Keep the owner's own habits: ":D", parentheses for asides, self-deprecating jokes, second person,
plain "you can ... then ..." sentences. Don't sand those off.

## Run page sections go in the Jump to bar

A section added to the run page (`#detail-content` in `run.py`) gets a button in
the Jump to bar above it, in page order, and `tabindex="-1"` on its container.
`infra/tests/test_jump_bar.py` fails until they match. A section that is empty
for a run hides its button by itself.

## Branches: gamma is the base, main is prod

`gamma` is the trunk for new work. Branch every change from the current
`origin/gamma` (not `main`), merge it back into `gamma` with `--no-ff`, and deploy
it with `python tools/ship.py gamma` (never a raw `git push`). Prod is downstream:
`python tools/ship.py prod` fast-forwards `main` to `origin/gamma` (no merge commit
on `main`), prints the plan, and ships only with `--confirm-prod <sha7>` for the
sha the owner approved. Nothing reaches `main` except through `gamma`, so prod gets
everything that was on gamma at that point. A change that must not ship is reverted
on `gamma` first. A PreToolUse hook in `.claude/settings.json` blocks raw pushes to
gamma/main and direct `tools/deploy.py` runs; a STALLED line or
`local_data/deploy-logs/ALERT` means a step is over budget (the deploy keeps going).
Details are in the README's Deploying section.

## Worktrees: assume someone else is working here too

Other sessions work in this repo at the same time, on the same files and
branches. Assume they are, even when nothing shows it.

- Do every change in a worktree of your own, branched from a fresh
  `origin/gamma`: `git worktree add -b <branch> "../smst-wt-<branch>" origin/gamma`.
  Never switch branches, stash, commit or reset in the repo folder or in
  someone else's worktree; their uncommitted work is theirs.
- Don't build on a local branch you didn't make. Re-fetch before merging or
  pushing: if `origin/gamma` moved, merge onto the new tip, and say what else
  is riding along before it goes to prod.
- Deploy with `tools/ship.py` from your own worktree; leave the repo folder alone. It
  pushes (the hook only validates), then builds the pushed commit in an export that borrows the repo folder's
  ignored inputs (`cdk.context.json`, art, venv), and only one deploy runs at
  a time. If yours stops on the deploy lock, wait and push again; don't
  `--break-lock` unless `tools/deploy.py --lock-status` shows it is over an
  hour old and nothing is deploying.
- Clean up the completed worktree and topic branch after verifying the merge
  on its upstream branch. Follow the cleanup rule in `AGENTS.md`: remove
  worktrees ONLY with `python tools/worktree_remove.py <worktree>` (it unlinks
  junctions first and guards the main checkout's art), never with
  `git worktree remove` or `rm -r` directly.

## Run data questions go to the DuckDB

Answer questions about run data (what winners pick, deck makeup, fight damage)
from `local_data/run_db/runs.duckdb`, opened read-only, in the main session. Do
not load run JSON in a script for this. Check its build date and newest run first
and rebuild with `tools/run_db.py --fetch-notes` when it is stale.

Cards get reworked between game versions. Before any figure about a card, read
its history in the `changes` table and count only runs on or after its last
change (`card_last_change`, `runs.build_key`). Give the version range and run
count beside the figure. Querying, refreshing from production, game versions,
turn logs and keeping the builder in step with the run record are in
[AGENTS.md](AGENTS.md#run-database-duckdb).

## Screenshots

The README screenshots (`images/site-overview.png`, `site-run-detail.png`,
`site-card-stats.png`) show the live UI. When a change alters what one of those
pages looks like, retake that screenshot in the same change. Build a preview
(`python build_site.py`, then `python tools/serve_site.py`) from a folder with
the Steam ID in its path so co-op runs read the right player.

## The C: drive is not scratch space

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

## Bug fixes and infra changes: Codex reviews first

Before building a bug fix or an infrastructure change, send the diagnosis and the
planned change to Codex (`gpt-6.2-astra` for involved fixes, `gpt-6.2-sol`
otherwise; never Terra) through the Codex CLI and read its review. When a
fix has both a code part and an infra part, put them in one review so they are
judged together. Give it the evidence (numbers, log lines, the code in question)
and ask what else could explain it, what is wrong with each change, and a verdict
per change. Fold in what holds up, say what was set aside and why, and tell the
owner what the review changed. The owner's approval of a plan does not replace
the review. Usage limits and how to call it are in the owner's steering notes on
Codex second opinions. Terra gets one round. Scripts under tools/ that only guard our own workflow (push guard, worktree removal) skip Terra and get one Sol round.

## Every change goes through the review board

`docs/review-board.md` is the shared charter and changelog for every change:
- **What it holds:** the members (requester, Codex Sol, the Opus reviewer, and Terra for plans), the steps, the owner's settled calls, the approved copy, and the loop rules.
- **Read it** before planning, reviewing or signing off a change, and add each change's entries there.
- **Tier first:** small page changes (UI tweak, copy, layout, one feedback item) get one Sol review plus a browser check, about 15 minutes, then gamma. The full board is only for data, parser, infra and deploy changes. Reviewer extras the owner didn't ask for never hold up a ship.
- **Loop rules:**
  - Every review request states the threat model: guards and safety tools stop accidents, not a deliberate attacker. Only findings an honest mistake or normal use could hit block a ship.
  - One review round. The doer fixes what blocks, then it ships. A second round only when that fix itself broke something.
  - Everything else (deliberate-evasion paths, hardening, nits) goes on a known-gaps list in the report, not into another round.
  - The main session writes no fixes; review findings go to a doer.
  - Before starting, fetch gamma and check other sessions' recent commits for the same files.
  - A job not done in 5 minutes gets checked.
  - All new copy goes to the owner in one request.
