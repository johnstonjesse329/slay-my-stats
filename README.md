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

### Suggestions, and whether they help

Click Suggestion in the game's top bar and the mod marks cards, relics, events, rests and the next map room, each with a short reason. You always ask for it, and it never shows unless you do. They come from [spirenet](https://github.com/YuuLuo/spirenet) by YuuLuo, MIT licensed.

<img src="site/whats-new/screenshots/suggestions-card-reward.webp" alt="Suggested card in a card reward" width="49%"> <img src="site/whats-new/screenshots/suggestions-map.webp" alt="Suggested route on the map" width="49%">

Each floor of a run shows whether you followed the suggestion.

![Run timeline showing which suggestions you followed](site/whats-new/screenshots/spirenet-suggestions-timeline.webp)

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

Card and relic pick and win rates on reward screens and in the compendium, with the synergies a card wants and gives. A **Run strength** panel in the top bar shows your stats and your party's, a tab per act with each fight.

<img src="site/whats-new/screenshots/in-game-stats-card-reward.webp" alt="In-game card reward with win and pick rates" width="49%"> <img src="site/whats-new/screenshots/in-game-stats-run-strength.webp" alt="In-game run strength panel" width="49%">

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
