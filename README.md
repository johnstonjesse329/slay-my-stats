# slay-my-stats

Slay the Spire 2 run analysis, focused on you and your progression rather than social stats.
[Upload your run history by hand](https://slay-my-stats.com/upload) or install the
[Slay My Stats mod](https://github.com/johnstonjesse329/slay-my-stats-mod#install) for automatic
uploads, detailed fight logs and in-game stats. Your profile lives at `/u/<name>`.

## What you get

### Your runs, floor by floor

Every run with its path, fights, and deck and relics floor by floor. Drag across the floor charts to see what changed in a stretch, and open the final deck's **Explore synergies** to see what feeds what. Each run gets a rating (OP, Hype, Mid or Rough) and a Keeping Up by Floor view.

![Runs tab showing a run's rating and Keeping Up by Floor](images/site-run-detail.png)

### What if

Explore other deck builds that fit a synergy in the same run, whether it won or lost.

![The What if tab with the Exhaust path open](site/whats-new/screenshots/what-if-path.webp)

### Overview and ascension progress

Totals, an ascension tracker (each character's highest win, with the game's Dread gem past A10) and win rates and records per character, plus "Wins and drafting help" plots of how your wins and ascension progress.

![Overview tab of a player profile](images/site-overview.png)

### Cards and relics

Pick and win rates for every card and relic, yours beside every player's, plus seed lookup.

![Cards tab with card pick rates](images/site-card-stats.png)

### Playing with others

When the other players uploaded too, each seat's copy of a multiplayer run sits in a tab, and **Everyone** compares HP, damage and gold. Teammate support adds up what each player contributed, and the Partners tab shows your records with the people you play with.

<img src="site/whats-new/screenshots/partners-pair.webp" alt="Partners tab for a pair of players" width="49%"> <img src="site/whats-new/screenshots/coop-teammate-support-table.webp" alt="Teammate support table" width="49%">

### Players, OP runs and Tips

Browse everyone who has uploaded, every OP win with its final deck and relics, and short tips from guide videos and creators, filterable by character, topic or creator.

<img src="site/whats-new/screenshots/players-op-runs-op-runs.webp" alt="OP runs page" width="49%"> <img src="site/whats-new/screenshots/players-op-runs-players.webp" alt="Players page" width="49%">

### In the game, with the [mod](https://github.com/johnstonjesse329/slay-my-stats-mod#install)

Card and relic pick and win rates on reward screens and in the compendium, with the synergies a card wants and gives.

![In-game card reward with Slay My Stats win and pick rates](site/whats-new/screenshots/in-game-stats-card-reward.webp)

A **Run strength** panel in the top bar shows your stats and your party's, with a tab per act and each fight.

![In-game run strength panel](site/whats-new/screenshots/in-game-stats-run-strength.webp)

**Suggestions** for cards, relics, events, rests and the map, only when you click the button, each with a short reason. They come from [spirenet](https://github.com/YuuLuo/spirenet) by YuuLuo, MIT licensed.

<img src="site/whats-new/screenshots/suggestions-card-reward.webp" alt="Suggested card in a card reward" width="49%"> <img src="site/whats-new/screenshots/suggestions-map.webp" alt="Suggested route on the map" width="49%">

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
