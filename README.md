# slay-my-stats

Slay the Spire 2 run analysis, focused on you and your progression rather than social stats.
[Upload your run history by hand](https://slay-my-stats.com/upload) or install the
[Slay My Stats mod](https://github.com/johnstonjesse329/slay-my-stats-mod#install) for automatic
uploads, detailed fight logs and in-game stats. Your profile lives at `/u/<name>`.

## Get better, not just count wins

Slay My Stats is built to help you improve. Upload your runs (or let the [mod](https://github.com/johnstonjesse329/slay-my-stats-mod#install) do it) and the site shows where you stand, what to work on, and whether it's working.

### Curated tips

Hundreds of short gameplay tips pulled from guide videos and creators, each linking back to where it came from with its date and game build. Filter by character, topic (pathing, elites, deckbuilding, card picks, shops...) or creator.

![Tips page with topic and character filters](images/site-tips.png)

### A bot that plays at your level and beyond, and a log of how you compare

The mod brings in [spirenet](https://github.com/YuuLuo/spirenet) by YuuLuo (MIT licensed), a bot trained to play Slay the Spire 2. At Ascension 10 it wins 90.4% of games with Defect, 89.9% with Silent and 87.6% with Ironclad (see its [published results](https://github.com/YuuLuo/spirenet#results-v21-on-game-v01140)). Click Suggestion in the game's top bar and it shows its pick for your next choice: pathing, cards, shops and events, each with a short reason.

Every run logs what the bot would have picked, even when you don't ask. When you do ask, the run also logs what you picked and whether you went another way. The site lays it out floor by floor: for each screen, what the bot picked, what you took, and whether you followed it, with a count in the header for the screens you asked about and the ones you didn't. The bot doesn't win every run, so lean on it less as you improve.

<img src="images/game-map-suggestion.webp" alt="In-game map with the bot's suggested route in green" width="49%"> <img src="images/game-card-reward-suggestion.webp" alt="In-game card reward with the bot's suggested card" width="49%">

![A run's Suggestions section: followed 78 of 82 on screens asked, 5 of 5 not asked, and a floor expanded to show the bot's pick against yours](images/site-suggestions-followed.png)

### Trends that show your improvement

**Wins and drafting help** on your Overview page plots, per character: the suggestions you asked for in each run, your win % over your last 20 runs, and the highest ascension you've won so far. The goal is a better win rate while asking for fewer suggestions over time, which shows your drafting, pathing and shopping improving.

![Wins and drafting help: suggestions asked, win % and highest ascension won per character](images/site-drafting-help.png)

The ascension tracker shows each character's highest win and the climb to A10 and Dread.

![Overview tab with the ascension tracker](images/site-overview.png)

### See why a run went the way it did

Every run floor by floor: path, fights, deck and relics. Drag across the floor charts to see what changed in a stretch, and open **Explore synergies** to see what feeds what. Each run gets a rating (OP, Hype, Mid or Rough) and a Keeping Up by Floor view. **What if** explores other builds that fit a synergy in the same run, win or lose.

![Runs tab showing a run's rating and Keeping Up by Floor](images/site-run-detail.png)

![The What if tab with the Exhaust path open](site/whats-new/screenshots/what-if-path.webp)

### In the game

Card and relic pick and win rates on reward screens and in the compendium, with the synergies a card wants and gives.

![In-game card reward with win and pick rates](site/whats-new/screenshots/in-game-stats-card-reward.webp)

A **Run strength** mark in the top bar shows how the run is going against winning runs: hover for the act's fights, click for the full panel with your stats, your party's, and a tab per act.

<img src="images/game-run-strength-hover.webp" alt="Run strength hover tip on the map" width="49%"> <img src="images/game-run-strength-panel.webp" alt="Run strength panel, Act 1 tab" width="49%">

### Cards, relics, and playing with others

Pick and win rates for every card and relic, yours beside every player's, plus seed lookup. Multiplayer runs show each seat's copy in a tab, Teammate support, and a Partners tab with your records with the people you play with. Players and OP runs pages let you browse everyone who has uploaded and every OP win.

<img src="site/whats-new/screenshots/partners-pair.webp" alt="Partners tab for a pair of players" width="49%"> <img src="site/whats-new/screenshots/players-op-runs-op-runs.webp" alt="OP runs page" width="49%">

![Cards tab with card pick rates](images/site-card-stats.png)

Plus a sticky filter bar with saved presets and shareable links, and a What's new page for site and mod updates. The full page-by-page tour is in [docs/site-tour.md](docs/site-tour.md).

## Run it locally

```sh
python -m venv infra/.venv
infra\.venv\Scripts\pip install -r infra/requirements.txt
infra\.venv\Scripts\python.exe build_site.py                   # builds dist/
infra\.venv\Scripts\python.exe tools/serve_site.py --port 8123 # http://127.0.0.1:8123/
```

Tests: `infra\.venv\Scripts\python.exe -m unittest discover infra/tests`

More (local uploads, previews, the build tools) in [docs/development.md](docs/development.md).

## Deploys

Deploys go through `tools/ship.py` and the release train, never a hand-typed push: see
[Deploying](docs/development.md#deploying) and the [release train](docs/development.md#release-train).

## Docs

| Doc | What's in it |
| --- | --- |
| [docs/site-tour.md](docs/site-tour.md) | What each page and feature does |
| [docs/architecture.md](docs/architecture.md) | AWS layout, stored data, uploads, mod uploads, stats |
| [docs/development.md](docs/development.md) | Local setup, tests, deploying, releases |
| [docs/repository-layout.md](docs/repository-layout.md) | What lives where |
| [docs/game-data.md](docs/game-data.md) | Refreshing data after a game update |

## Contributing

Issues, bug reports and ideas are welcome. This is a passion project and I'd like to keep steering it,
so for anything bigger than a fix, please open an issue first.

## License

Code is [MIT](LICENSE), © 2026 Jesse Johnston. The game's art, card data and other assets are Mega Crit's,
from Slay the Spire 2, and aren't included here. This is a fan project, not affiliated with or endorsed by Mega Crit.
