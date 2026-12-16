# slay-my-stats

Slay the Spire 2 run analysis, focused on you and your progression rather than social stats.
[Upload your run history by hand](https://slay-my-stats.com/upload) or install the
[Slay My Stats mod](https://github.com/johnstonjesse329/slay-my-stats-mod#install) for automatic
uploads, detailed fight logs and in-game stats. Your profile lives at `/u/<name>`.

![Overview tab of a player profile](images/site-overview.png)

## What you get

**On the site**

- **Overview:** totals, an ascension tracker (each character's highest win, with the game's Dread gem past A10) and win rates and records per character. "Wins and drafting help" plots how your wins and ascension progress over your runs.
- **Runs:** every run with its path, fights, and deck and relics floor by floor. Drag across the floor charts to see what changed in a stretch, and open the final deck's **Explore synergies** to see what feeds what.
- **Run strength:** each run gets a rating (OP, Hype, Mid or Rough) and a Keeping Up by Floor view.
- **Multiplayer:** when the other players uploaded too, each seat's copy of the run sits in a tab, and **Everyone** compares HP, damage and gold. A **Partners** tab shows your records with the people you play with.
- **Cards, Relics, Seeds:** pick and win rates for every card and relic, yours beside every player's, plus seed lookup.
- **Players and OP runs:** browse everyone who has uploaded, and every OP win with its final deck and relics.
- **Tips:** short tips from guide videos and creators, filterable by character, topic or creator.
- **Filters and What's new:** a sticky filter bar with saved presets and shareable links, and a What's new page for site and mod updates.

![Runs tab showing a run's rating and Keeping Up by Floor](images/site-run-detail.png)

**In the game, with the [mod](https://github.com/johnstonjesse329/slay-my-stats-mod#install)**

- Card and relic pick and win rates on reward screens and in the compendium.
- **Run strength** panel in the top bar: your stats and your party's, a tab per act with each fight.
- **Suggestions** for cards, relics, events, rests and the map, only when you click the button, each with a short reason. They come from [spirenet](https://github.com/YuuLuo/spirenet) by YuuLuo, MIT licensed.
- Every toggle can be turned off in the mod's settings.

![In-game run strength panel](site/whats-new/screenshots/in-game-stats-run-strength.webp)

The full page-by-page tour is in [docs/site-tour.md](docs/site-tour.md).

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
